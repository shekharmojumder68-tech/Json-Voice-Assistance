"""FastAPI backend: WAV in -> Sarvam STT -> LLM -> Sarvam TTS -> WAV out.

Run:
    pip install -r requirements.txt
    export SARVAM_API_KEY=sk_...
    uvicorn main:app --host 0.0.0.0 --port 8000

The ESP32 POSTs raw WAV bytes (Content-Type: audio/wav) to /ask and gets WAV
bytes back, which it saves to LittleFS and plays. No JSON on the wire: any
alarm the user asked for comes back in response headers, so the firmware needs
no parser.

    X-Intent:      set_alarm | cancel_alarm | none
    X-Alarm-Epoch: unix seconds (only when X-Intent is set_alarm)
    X-Alarm-HHMM:  1051  (human readable, for the serial log)
    X-Transcript / X-Reply: URL-encoded text, also for the log
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import struct
import wave
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

SARVAM_KEY = os.environ.get("SARVAM_API_KEY", "")
# overridable so you can point the backend at a proxy or a local fake server
BASE = os.getenv("SARVAM_BASE_URL", "https://api.sarvam.ai").rstrip("/")

STT_MODEL = os.getenv("STT_MODEL", "saarika:v2.5")
LLM_MODEL = os.getenv("LLM_MODEL", "sarvam-m")
TTS_MODEL = os.getenv("TTS_MODEL", "bulbul:v2")
TTS_SPEAKER = os.getenv("TTS_SPEAKER", "anushka")
LANG = os.getenv("LANG_CODE", "bn-IN")
SAMPLE_RATE = int(os.getenv("TTS_SAMPLE_RATE", "16000"))  # 16 kHz keeps files small
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))
# On a public URL anyone could burn your Sarvam credits. Set DEVICE_KEY on the
# server and the same string in the firmware's config.h; empty = no check (LAN only).
DEVICE_KEY = os.getenv("DEVICE_KEY", "")

DEFAULT_PROMPT = (
    "তুমি একটি ছোট ভয়েস অ্যাসিস্ট্যান্ট। তোমার নাম জেসন (Json)। "
    "উত্তর সবসময় এবং শুধুমাত্র বাংলায় দেবে — একটি ইংরেজি শব্দও নয়, ইংরেজি অক্ষর নয়। "
    "প্রযুক্তির নাম (যেমন Wi-Fi, AI) দরকার হলে বাংলা বানানে লেখো (ওয়াই-ফাই, কৃত্রিম বুদ্ধিমত্তা)। "
    "উত্তর হবে ছোট, কথ্য ভাষার মতো, সর্বোচ্চ দুই বাক্য। "
    "কোনো মার্কডাউন, তারকাচিহ্ন, তালিকা বা ইমোজি নয়, কারণ উত্তরটি কথা বলে শোনানো হবে। "
    "সংখ্যা বাংলা অঙ্কে বা বাংলা শব্দে লেখো (১২ বা বারো), ইংরেজি অঙ্কে নয়।"
)
SYSTEM_PROMPT = os.getenv("SYSTEM_PROMPT", DEFAULT_PROMPT)

app = FastAPI(title="ESP32 Bangla assistant backend")
client = httpx.AsyncClient(timeout=40)


@app.on_event("shutdown")
async def _shutdown() -> None:
    await client.aclose()


# ---------------------------------------------------------------- Bangla guard
# Everything the TTS reads out must be Bangla. The model is told so, but models
# slip - so anything Latin that reaches us is cleaned, and an answer that is
# mostly English is replaced instead of being spoken with a broken accent.
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
FORCE_BANGLA = os.getenv("FORCE_BANGLA", "1") != "0"

NOT_BANGLA_REPLY = "দুঃখিত, বুঝতে পারিনি। আবার একটু বলবে?"


def _latin_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if c.isascii()) / len(letters)


def clean_for_tts(text: str) -> str:
    """Markdown out, Bangla punctuation and Bangla digits in."""
    t = text.strip()
    t = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", t)      # markdown links
    t = t.replace("**", "").replace("*", "").replace("`", "").replace("#", "")
    t = re.sub(r"(?m)^\s*[-•]\s*", "", t)          # bullet markers
    t = re.sub(r"(?m)^\s*\d+[.)]\s*", "", t)        # "1." / "2)" list numbers
    t = re.sub(r"[A-Za-z]+", "", t)                  # no latin letters
    t = re.sub(r"[ \t]+", " ", t)
    t = t.replace(".", "।").replace("!", "।").replace(";", "।")
    t = t.translate(BN_DIGITS)
    t = re.sub(r"\s+", " ", t).strip(" ।")
    return t + "।" if t else ""


def ensure_bangla(text: str) -> str:
    """Used for every reply before TTS."""
    if not FORCE_BANGLA:
        return text
    if _latin_ratio(text) > 0.25:                    # answered in English
        print(f"[bangla-guard] latin-heavy reply replaced: {text[:60]!r}")
        return NOT_BANGLA_REPLY
    cleaned = clean_for_tts(text)
    return cleaned or NOT_BANGLA_REPLY


def _headers(json_body: bool = False) -> dict[str, str]:
    if not SARVAM_KEY:
        raise HTTPException(500, "SARVAM_API_KEY is not set on the server")
    h = {"api-subscription-key": SARVAM_KEY}
    if json_body:
        h["Content-Type"] = "application/json"
    return h


# --------------------------------------------------------------------- Sarvam
def trim_silence(wav: bytes, frame_ms: int = 20, keep_ms: int = 120) -> bytes:
    """Drop leading/trailing silence so Sarvam has less audio to chew on.
    The board's VAD ends the clip, but ~0.5 s of tail still goes with it."""
    decoded = _wav_pcm(wav)
    if decoded is None:
        return wav
    pcm, params = decoded
    rate, channels, bits = params
    if bits != 16 or not pcm:
        return wav

    step = max(2, int(rate * frame_ms / 1000) * 2 * channels)
    frames = [pcm[i:i + step] for i in range(0, len(pcm), step)]
    levels = []
    for fr in frames:
        acc = 0
        count = 0
        for i in range(0, len(fr) - 1, 2):
            v = int.from_bytes(fr[i:i + 2], "little", signed=True)
            acc += v * v
            count += 1
        levels.append((acc / count) ** 0.5 if count else 0.0)

    if not levels:
        return wav
    peak = max(levels)
    if peak <= 0:
        return wav
    thresh = max(peak * 0.08, 60.0)

    first = next((i for i, v in enumerate(levels) if v > thresh), 0)
    last = next((i for i, v in enumerate(reversed(levels)) if v > thresh), 0)
    keep_frames = max(1, int(keep_ms / frame_ms))
    first = max(0, first - keep_frames)
    end = len(frames) - max(0, last - keep_frames)
    if end <= first:
        return wav

    return _pcm_to_wav(b"".join(frames[first:end]), params)


async def transcribe(wav: bytes) -> str:
    files = {"file": ("audio.wav", wav, "audio/wav")}
    data = {"model": STT_MODEL, "language_code": LANG}
    r = await client.post(f"{BASE}/speech-to-text", headers=_headers(), files=files, data=data)
    if r.status_code != 200:
        raise HTTPException(502, f"STT failed: {r.status_code} {r.text[:200]}")
    return (r.json().get("transcript") or "").strip()


def system_prompt_now() -> str:
    """The model has no clock, so hand it the real one on every request."""
    now = datetime.now(TZ)
    return (
        SYSTEM_PROMPT
        + f"\n\nএখনকার সময়: {bangla_clock(now.hour, now.minute)} "
        + f"({now.day}/{now.month}/{now.year})। সময় জিজ্ঞাসা করলে ঠিক এই সময়টাই বলবে।"
    )


async def think(text: str, system: str | None = None, max_tokens: int = 120) -> str:
    payload = {
        "model": LLM_MODEL,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system or system_prompt_now()},
            {"role": "user", "content": text},
        ],
    }
    r = await client.post(f"{BASE}/v1/chat/completions", headers=_headers(True), json=payload)
    if r.status_code != 200:
        raise HTTPException(502, f"LLM failed: {r.status_code} {r.text[:200]}")
    return r.json()["choices"][0]["message"]["content"].strip()


async def speak(text: str, sample_rate: int | None = None) -> bytes:
    # bulbul:v2 accepts up to 500 characters per request
    payload = {
        "text": text[:490],
        "target_language_code": LANG,
        "speaker": TTS_SPEAKER,
        "model": TTS_MODEL,
        "speech_sample_rate": sample_rate or SAMPLE_RATE,
        "enable_preprocessing": True,
    }
    r = await client.post(f"{BASE}/text-to-speech", headers=_headers(True), json=payload)
    if r.status_code != 200:
        raise HTTPException(502, f"TTS failed: {r.status_code} {r.text[:200]}")
    audios = r.json().get("audios") or []
    if not audios:
        raise HTTPException(502, "TTS returned no audio")
    return base64.b64decode(audios[0])


# --------------------------------------------------------------------- speed
# Two tricks keep the answer snappy:
#   1. the LLM answer is streamed, and TTS starts on the first finished sentence
#      instead of waiting for the whole reply
#   2. the joined WAV is re-encoded to 32 kbps MP3 (about 8x less to download to
#      the ESP32, which is on a slow TLS link)
SENTENCE_ENDS = "।?!.\n"
MIN_SENTENCE = 8
CLAUSE_MIN = 24          # a comma counts as a break once we have this much text


async def think_stream(text: str, system: str | None = None, max_tokens: int = 120):
    """Yield the model answer token by token."""
    payload = {
        "model": LLM_MODEL,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "stream": True,
        "messages": [
            {"role": "system", "content": system or system_prompt_now()},
            {"role": "user", "content": text},
        ],
    }
    async with client.stream(
        "POST", f"{BASE}/v1/chat/completions", headers=_headers(True), json=payload
    ) as r:
        if r.status_code != 200:
            body = (await r.aread())[:200]
            raise HTTPException(502, f"LLM stream failed: {r.status_code} {body}")
        async for line in r.aiter_lines():
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
                delta = chunk["choices"][0].get("delta", {}).get("content") or ""
            except (json.JSONDecodeError, KeyError, IndexError):
                continue
            if delta:
                yield delta


def _split_sentences(buf: str) -> tuple[list[str], str]:
    """Pull finished sentences out of the buffer, keep the tail."""
    out: list[str] = []
    while True:
        idx = max(buf.rfind(c) for c in SENTENCE_ENDS)
        if idx < MIN_SENTENCE:
            if len(buf) >= CLAUSE_MIN:
                idx = buf.rfind(",")
            if idx < MIN_SENTENCE:
                return out, buf
        out.append(buf[: idx + 1].strip())
        buf = buf[idx + 1 :]


def _wav_pcm(wav_bytes: bytes) -> tuple[bytes, tuple[int, int, int]] | None:
    """Return (pcm, (rate, channels, bits)) or None if it is not a plain WAV."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            params = (w.getframerate(), w.getnchannels(), w.getsampwidth() * 8)
            return w.readframes(w.getnframes()), params
    except Exception:  # noqa: BLE001
        return None


def _pcm_to_wav(pcm: bytes, params: tuple[int, int, int]) -> bytes:
    rate, channels, bits = params
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(bits // 8)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _to_mp3(wav_bytes: bytes) -> bytes | None:
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        return None
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-ac", "1", "-b:a", "32k", "-f", "mp3",
             "-id3v2_version", "0", "-write_xing", "0", "pipe:1"],
            input=wav_bytes, capture_output=True, timeout=30,
        )
        return out.stdout if out.returncode == 0 and out.stdout else None
    except Exception:  # noqa: BLE001
        return None


async def streamed_answer(text: str, want_mp3: bool = True) -> tuple[str, bytes, str]:
    """Answer + audio. Returns (reply_text, audio_bytes, media_type).
    want_mp3=False gives plain WAV, which needs no decoder on the board."""
    system = system_prompt_now()
    buf = ""
    sentences: list[str] = []
    tasks: list[asyncio.Task] = []
    full = ""

    async for delta in think_stream(text, system=system):
        full += delta
        buf += delta
        ready, buf = _split_sentences(buf)
        for sentence in ready:
            sentences.append(sentence)
            tasks.append(asyncio.create_task(speak(sentence)))
            # keep at most 4 TTS calls in flight, but do not block the stream
            if len(tasks) >= 8:
                await asyncio.gather(*tasks)
                tasks.clear()

    tail = buf.strip()
    if tail:
        sentences.append(tail)
        tasks.append(asyncio.create_task(speak(tail)))
    if not sentences:
        return full.strip(), b"", "audio/wav"

    parts = await asyncio.gather(*tasks)

    # each sentence becomes its own MP3 and the raw frames are joined, so the
    # last serial ffmpeg pass (~150-250 ms) disappears
    if want_mp3:
        encoded = [_to_mp3(part) for part in parts]
        if encoded and all(encoded):
            return " ".join(sentences), b"".join(encoded), "audio/mpeg"  # type: ignore[arg-type]

    if len(parts) == 1:
        wav = parts[0]
    else:
        decoded = [_wav_pcm(part) for part in parts]
        if all(d is not None for d in decoded) and len({d[1] for d in decoded}) == 1:
            pcm = b"".join(d[0] for d in decoded if d)
            wav = _pcm_to_wav(pcm, decoded[0][1])  # type: ignore[index]
        else:
            wav = parts[0]           # formats differ: play the first sentence only

    return " ".join(sentences), wav, "audio/wav"


# --------------------------------------------------------------------- alarms
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")

ALARM_WORDS = ("alarm", "alar", "alerm", "অ্যালার্ম", "এলার্ম", "এলার্ম", "অ্যালার্মটি")
CANCEL_WORDS = ("cancel", "bondho", "বন্ধ", "off", "bad", "বাদ", "মুছে")

# spoken Bangla numbers 0-59, same words the offline clips use
BANGLA_NUMBERS = [
    "শূন্য", "এক", "দুই", "তিন", "চার", "পাঁচ", "ছয়", "সাত", "আট", "নয়",
    "দশ", "এগারো", "বারো", "তেরো", "চৌদ্দ", "পনেরো", "ষোলো", "সতেরো", "আঠারো", "উনিশ",
    "বিশ", "একুশ", "বাইশ", "তেইশ", "চব্বিশ", "পঁচিশ", "ছাব্বিশ", "সাতাশ", "আটাশ", "ঊনত্রিশ",
    "ত্রিশ", "একত্রিশ", "বত্রিশ", "তেত্রিশ", "চৌত্রিশ", "পঁয়ত্রিশ", "ছত্রিশ", "সাঁইত্রিশ", "আটত্রিশ", "ঊনচল্লিশ",
    "চল্লিশ", "একচল্লিশ", "বিয়াল্লিশ", "তেতাল্লিশ", "চুয়াল্লিশ", "পঁয়তাল্লিশ", "ছেচল্লিশ", "সাতচল্লিশ", "আটচল্লিশ", "ঊনপঞ্চাশ",
    "পঞ্চাশ", "একান্ন", "বায়ান্ন", "তিপ্পান্ন", "চুয়ান্ন", "পঞ্চান্ন", "ছাপ্পান্ন", "সাতান্ন", "আটান্ন", "ঊনষাট",
]


def _build_word_map() -> dict[str, str]:
    """'পঞ্চাশ' -> '50', 'দশটা' -> '10 টা', 'সাতটায়' -> '7 টা'."""
    m: dict[str, str] = {}
    for n, word in enumerate(BANGLA_NUMBERS):
        m[word] = str(n)
        m[word + "ে"] = str(n)          # পঞ্চাশে -> 50
        if 1 <= n <= 12:                # hour forms keep the টা, the regex needs it
            for suffix in ("টা", "টায়", "টার", "টাতে"):
                m[word + suffix] = f"{n} টা"
    return m


WORD2NUM = _build_word_map()
_WORD_KEYS = sorted(WORD2NUM, key=len, reverse=True)
WORD_RE = re.compile(
    r"(?<![\u0980-\u09FF])(?:" + "|".join(re.escape(k) for k in _WORD_KEYS) + r")(?![\u0980-\u09FF])"
)

# "somoy koto / koyta baje / ki time" - answered from the real clock, never by the LLM
TIME_WORDS = (
    "সময়", "সময়ে", "somoy", "shomoy", "সোময়", "time", "টাইম",
    "বাজে", "বাজে?", "baje", "কয়টা", "koyta", "কত", "ঘড়ি", "ghori", "ঘড়িতে",
)

PM_WORDS = ("pm", "p.m", "বিকেল", "বিকাল", "সন্ধ্যা", "রাত", "রাতে", "দুপুর", "বেলা")
AM_WORDS = ("am", "a.m", "সকাল", "সকালে", "ভোর", "ভোরে")


def is_time_question(text: str) -> bool:
    low = text.lower()
    if is_alarm_request(text):
        return False
    return any(w in low for w in TIME_WORDS)


def is_alarm_request(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in ALARM_WORDS)


def is_cancel_request(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in CANCEL_WORDS)


def _digitise(text: str) -> str:
    """Bangla digits and number words -> plain digits, so one regex covers all."""
    t = text.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
    return WORD_RE.sub(lambda mo: f" {WORD2NUM[mo.group(0)]} ", t)


def extract_time(text: str) -> tuple[int, int] | None:
    """Returns (hour24, minute) or None."""
    t = _digitise(text)
    low = t.lower()
    is_pm = any(w in low for w in PM_WORDS)
    is_am = any(w in low for w in AM_WORDS)

    hh = mm = None
    # 10:51 / 10.51
    m = re.search(r"(\d{1,2})\s*[:.]\s*(\d{1,2})", t)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
    else:
        # 10 টা 51 / দশটা পঞ্চাশে -> "10 টা 50"
        m = re.search(
            r"(\d{1,2})\s*(?:টা|টায়|টার|টাতে|ta\b|tar\b|tay\b|baje|বাজে)[\s\-]*(\d{1,2})", t
        )
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
        else:
            # just an hour: "সকাল সাতটায়"
            m = re.search(r"(\d{1,2})", t)
            if m:
                hh, mm = int(m.group(1)), 0

    if hh is None or mm is None:
        return None
    if not (0 <= hh <= 23) or not (0 <= mm <= 59):
        return None

    if is_pm and hh < 12:
        hh += 12
    if is_am and hh == 12:
        hh = 0
    return hh, mm


async def llm_extract_time(text: str) -> tuple[int, int] | None:
    """Fallback: let the model normalise whatever STT produced."""
    ask = (
        "নিচের বাক্যে ব্যবহারকারী কোন সময়ে অ্যালার্ম চাইছে সেটি বের করো। "
        "শুধু 24 ঘণ্টার ফরম্যাটে HH:MM লিখো, আর কিছু নয়। না বুঝলে NONE লিখো।\n\n"
        f"বাক্য: {text}"
    )
    try:
        out = await think(ask, system="তুমি শুধু সময় বের করো। উত্তর হবে HH:MM অথবা NONE।", max_tokens=12)
    except HTTPException:
        return None
    m = re.search(r"(\d{1,2})\s*:\s*(\d{2})", out)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def next_occurrence(hh: int, mm: int) -> datetime:
    now = datetime.now(TZ)
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def bangla_clock(hh: int, mm: int) -> str:
    if 4 <= hh < 12:
        part = "সকাল"
    elif 12 <= hh < 16:
        part = "দুপুর"
    elif 16 <= hh < 19:
        part = "বিকেল"
    else:
        part = "রাত"
    h12 = hh % 12 or 12
    h_bn = str(h12).translate(BN_DIGITS)
    if mm == 0:
        return f"{part} {h_bn}টায়"
    return f"{part} {h_bn}টা {str(mm).translate(BN_DIGITS)} মিনিটে"


# --------------------------------------------------------------------- clips
# The board downloads all its offline Bangla clips from here, once, so you do
# not need Python or a LittleFS upload on your PC. Generated with Sarvam TTS and
# cached in memory; converted to 32 kbps mono MP3 when ffmpeg is available
# (100 kB total instead of ~1.3 MB of WAV, which would not fit in 1 MB LittleFS).

BN_NUM_WORDS = [
    "শূন্য", "এক", "দুই", "তিন", "চার", "পাঁচ", "ছয়", "সাত", "আট", "নয়",
    "দশ", "এগারো", "বারো", "তেরো", "চৌদ্দ", "পনেরো", "ষোলো", "সতেরো", "আঠারো", "উনিশ",
    "বিশ", "একুশ", "বাইশ", "তেইশ", "চব্বিশ", "পঁচিশ", "ছাব্বিশ", "সাতাশ", "আটাশ", "ঊনত্রিশ",
    "ত্রিশ", "একত্রিশ", "বত্রিশ", "তেত্রিশ", "চৌত্রিশ", "পঁয়ত্রিশ", "ছত্রিশ", "সাঁইত্রিশ", "আটত্রিশ", "ঊনচল্লিশ",
    "চল্লিশ", "একচল্লিশ", "বিয়াল্লিশ", "তেতাল্লিশ", "চুয়াল্লিশ", "পঁয়তাল্লিশ", "ছেচল্লিশ", "সাতচল্লিশ", "আটচল্লিশ", "ঊনপঞ্চাশ",
    "পঞ্চাশ", "একান্ন", "বায়ান্ন", "তিপ্পান্ন", "চুয়ান্ন", "পঞ্চান্ন", "ছাপ্পান্ন", "সাতান্ন", "আটান্ন", "ঊনষাট",
]

ASSISTANT_NAME_BN = os.getenv("ASSISTANT_NAME_BN", "জেসন")

CLIP_PHRASES = {
    "now": "এখন",
    "ta": "টা",
    "minute": "মিনিট",
    "name": f"আমার নাম {ASSISTANT_NAME_BN}। আমি তোমার ছোট্ট সহকারী।",
    "alarm_set": "আলার্ম সেট হয়ে গেছে।",
    "alarm_off": "আলার্ম বন্ধ করে দিলাম।",
    "alarm_ring": "উঠে পড়ো, আলার্ম বাজছে!",
    "listening": "বলো, শুনছি।",
    "bye": "ঠিক আছে, ডাকলে আবার শুনব।",
    "no_net": "এই মুহূর্তে ইন্টারনেট নেই।",
    "no_time": "সময় জানা নেই।",
}


def all_clip_texts() -> dict[str, str]:
    texts: dict[str, str] = {}
    for i, word in enumerate(BN_NUM_WORDS):
        texts[f"m{i:02d}"] = word
        if 1 <= i <= 12:
            texts[f"h{i:02d}"] = word
    texts.update(CLIP_PHRASES)
    return texts


_clip_cache: dict[str, bytes] = {}
_clip_format: str | None = None


def _wav_to_mp3(wav: bytes) -> bytes | None:
    """32 kbps mono MP3 (raw frames, same encoder settings as the replies), so
    all 83 clips fit in ~145 kB of flash."""
    return _to_mp3(wav)


@app.get("/clips.bin")
async def clips_bin(request: Request) -> Response:
    """Length-prefixed clip bundle: 'XC1' + fmt byte, then (u16 nameLen, name,
    u32 dataLen, data)*. The firmware writes each entry to LittleFS."""
    global _clip_format

    if not device_key_ok(request):
        raise HTTPException(401, "bad or missing X-Device-Key")
    if not SARVAM_KEY:
        raise HTTPException(500, "SARVAM_API_KEY is not set on the server")

    want_wav = request.headers.get("x-audio-format", "").lower() == "wav"

    if not _clip_cache:
        texts = all_clip_texts()
        print(f"[clips] generating {len(texts)} clips, this takes a minute")
        if want_wav:
            # 8 kHz mono WAV: ~700 kB for all clips, fits the 1 MB LittleFS, and
            # needs no MP3 decoder on the board
            for name, text in texts.items():
                wav = await speak(text, sample_rate=8000)
                # trim the silence around each word: ~30% smaller bundle
                _clip_cache[name] = trim_silence(wav, keep_ms=40)
            _clip_format = "wav"
        else:
            for name, text in texts.items():
                wav = await speak(text)
                mp3 = _wav_to_mp3(wav)
                _clip_cache[name] = mp3 if mp3 else wav
            _clip_format = "mp3" if _wav_to_mp3(await speak("এক")) else "wav"
        print(f"[clips] ready as {_clip_format}")

    fmt_byte = 1 if _clip_format == "mp3" else 0
    parts = [b"XC1", bytes([fmt_byte])]
    for name, data in _clip_cache.items():
        raw = name.encode("ascii")
        parts.append(len(raw).to_bytes(2, "little"))
        parts.append(raw)
        parts.append(len(data).to_bytes(4, "little"))
        parts.append(data)
    body = b"".join(parts)

    return Response(
        content=body,
        media_type="application/octet-stream",
        headers={"X-Clip-Count": str(len(_clip_cache)), "X-Clip-Format": _clip_format or "wav"},
    )


# --------------------------------------------------------------------- routes
def device_key_ok(request: Request) -> bool:
    """Header for the ESP32, ?key= so you can test from a browser."""
    if not DEVICE_KEY:
        return True
    supplied = request.headers.get("x-device-key") or request.query_params.get("key")
    return supplied == DEVICE_KEY


@app.get("/health")
async def health() -> dict:
    return {
        "ok": True,
        "key_set": bool(SARVAM_KEY),
        "device_key_set": bool(DEVICE_KEY),
        "language": LANG,
        "timezone": str(TZ),
        "stt": STT_MODEL,
        "llm": LLM_MODEL,
        "tts": f"{TTS_MODEL}/{TTS_SPEAKER}",
    }


@app.post("/ask")
async def ask(request: Request) -> Response:
    if not device_key_ok(request):
        raise HTTPException(401, "bad or missing X-Device-Key")

    wav = await request.body()
    if len(wav) < 1000:
        raise HTTPException(400, "audio body too small - send a WAV file")

    text = await transcribe(trim_silence(wav))
    intent = "none"
    alarm_epoch: int | None = None
    alarm_hhmm = ""
    audio: bytes = b""
    media_type = "audio/wav"

    if text and is_alarm_request(text):
        if is_cancel_request(text):
            intent = "cancel_alarm"
            reply = "আলার্ম বন্ধ করে দিলাম।"
        else:
            when_pair = extract_time(text) or await llm_extract_time(text)
            if when_pair:
                when = next_occurrence(*when_pair)
                alarm_epoch = int(when.timestamp())
                alarm_hhmm = when.strftime("%H%M")
                intent = "set_alarm"
                reply = f"{bangla_clock(when.hour, when.minute)} আলার্ম সেট করে দিয়েছি।"
            else:
                reply = "কখন আলার্ম বাজাবে বলো, যেমন সকাল সাতটা বা রাত দশটা ত্রিশ।"
    elif text and is_time_question(text):
        now = datetime.now(TZ)
        intent = "tell_time"
        reply = f"এখন {bangla_clock(now.hour, now.minute)}।"
        logger_line = f"{now:%H:%M} answered from the server clock"
        print(f"[time] {logger_line}")
    elif not text:
        reply = "কিছু শুনতে পাইনি।"
    else:
        # fastest path: streamed LLM + per-sentence TTS, already MP3-encoded
        want_mp3 = request.headers.get("x-audio-format", "").lower() != "wav"
        reply, audio, media_type = await streamed_answer(text, want_mp3=want_mp3)

    reply = ensure_bangla(reply)
    if not audio:                                       # short replies, or a fallback
        audio = await speak(reply)
        media_type = "audio/wav"

    headers = {
        "X-Intent": intent,
        "X-Transcript": quote(text, safe=""),
        "X-Reply": quote(reply, safe=""),
    }
    if alarm_epoch:
        headers["X-Alarm-Epoch"] = str(alarm_epoch)
        headers["X-Alarm-HHMM"] = alarm_hhmm
    if intent == "tell_time":
        now = datetime.now(TZ)
        headers["X-Time-HHMM"] = f"{now.hour:02d}{now.minute:02d}"

    headers["Content-Type"] = media_type
    return Response(content=audio, media_type=media_type, headers=headers)


@app.get("/tts")
async def tts_preview(text: str) -> Response:
    """Handy for testing: /tts?text=আমার নাম টুকু  returns a WAV."""
    return Response(content=await speak(text), media_type="audio/wav")
