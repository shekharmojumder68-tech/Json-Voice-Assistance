#!/usr/bin/env python3
"""Generate every offline Bangla clip the ESP32 needs, using Sarvam TTS.

    export SARVAM_API_KEY=sk_...
    python tools/make_clips.py --name জেসন

Output goes to firmware/esp32_bangla_assistant/data/clips/. If ffmpeg is on the
PATH each clip is also converted to a 32 kbps mono MP3 (about 10x smaller) and
the WAV is deleted - the firmware prefers .mp3 and falls back to .wav.

Then upload the folder to the board: Arduino IDE 2.x with the
"arduino-littlefs-upload" extension, or PlatformIO "Upload Filesystem Image".
"""

from __future__ import annotations

import argparse
import base64
import os
import shutil
import subprocess
import sys

import httpx

TTS_URL = "https://api.sarvam.ai/text-to-speech"

# 0-59, used for minutes and for the hour (1-12 reuses the same words)
NUM_WORDS = [
    "শূন্য", "এক", "দুই", "তিন", "চার", "পাঁচ", "ছয়", "সাত", "আট", "নয়",
    "দশ", "এগারো", "বারো", "তেরো", "চৌদ্দ", "পনেরো", "ষোলো", "সতেরো", "আঠারো", "উনিশ",
    "বিশ", "একুশ", "বাইশ", "তেইশ", "চব্বিশ", "পঁচিশ", "ছাব্বিশ", "সাতাশ", "আটাশ", "ঊনত্রিশ",
    "ত্রিশ", "একত্রিশ", "বত্রিশ", "তেত্রিশ", "চৌত্রিশ", "পঁয়ত্রিশ", "ছত্রিশ", "সাঁইত্রিশ", "আটত্রিশ", "ঊনচল্লিশ",
    "চল্লিশ", "একচল্লিশ", "বিয়াল্লিশ", "তেতাল্লিশ", "চুয়াল্লিশ", "পঁয়তাল্লিশ", "ছেচল্লিশ", "সাতচল্লিশ", "আটচল্লিশ", "ঊনপঞ্চাশ",
    "পঞ্চাশ", "একান্ন", "বায়ান্ন", "তিপ্পান্ন", "চুয়ান্ন", "পঞ্চান্ন", "ছাপ্পান্ন", "সাতান্ন", "আটান্ন", "ঊনষাট",
]

# {name} is replaced with --name
PHRASES = {
    "now": "এখন",
    "ta": "টা",
    "minute": "মিনিট",
    "name": "আমার নাম {name}। আমি তোমার ছোট্ট সহকারী।",
    "alarm_set": "আলার্ম সেট হয়ে গেছে।",
    "alarm_off": "আলার্ম বন্ধ করে দিলাম।",
    "alarm_ring": "উঠে পড়ো, আলার্ম বাজছে!",
    "listening": "বলো, শুনছি।",
    "bye": "ঠিক আছে, ডাকলে আবার শুনব।",
    "no_net": "এই মুহূর্তে ইন্টারনেট নেই।",
    "no_time": "সময় জানা নেই।",
}


def synth(text: str, key: str, lang: str, speaker: str, rate: int) -> bytes:
    payload = {
        "text": text,
        "target_language_code": lang,
        "speaker": speaker,
        "model": "bulbul:v2",
        "speech_sample_rate": rate,
        "enable_preprocessing": True,
    }
    r = httpx.post(TTS_URL, headers={"api-subscription-key": key}, json=payload, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"TTS failed for {text!r}: {r.status_code} {r.text[:200]}")
    audios = r.json().get("audios") or []
    if not audios:
        raise RuntimeError(f"no audio for {text!r}")
    return base64.b64decode(audios[0])


def main() -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_out = os.path.join(here, "firmware", "esp32_bangla_assistant", "data", "clips")

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=default_out)
    ap.add_argument("--lang", default="bn-IN")
    ap.add_argument("--speaker", default="anushka")
    ap.add_argument("--rate", type=int, default=16000)
    ap.add_argument("--name", default="জেসন", help="the assistant's name, spoken in the name clip")
    ap.add_argument("--no-mp3", action="store_true", help="keep WAV files only")
    ap.add_argument("--only", default="", help="comma separated clip names, e.g. name,alarm_set")
    args = ap.parse_args()

    key = os.environ.get("SARVAM_API_KEY", "")
    if not key:
        print("set SARVAM_API_KEY first", file=sys.stderr)
        return 1

    os.makedirs(args.out, exist_ok=True)
    ffmpeg = None if args.no_mp3 else shutil.which("ffmpeg")

    jobs: list[tuple[str, str]] = []
    for i, word in enumerate(NUM_WORDS):
        jobs.append((f"m{i:02d}", word))
        if 1 <= i <= 12:
            jobs.append((f"h{i:02d}", word))
    for base, text in PHRASES.items():
        jobs.append((base, text.format(name=args.name)))

    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        jobs = [j for j in jobs if j[0] in wanted]

    for base, text in jobs:
        wav = synth(text, key, args.lang, args.speaker, args.rate)
        wav_path = os.path.join(args.out, base + ".wav")
        with open(wav_path, "wb") as fh:
            fh.write(wav)
        if ffmpeg:
            mp3_path = os.path.join(args.out, base + ".mp3")
            subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-i", wav_path,
                 "-ac", "1", "-b:a", "32k", mp3_path],
                check=True,
            )
            os.remove(wav_path)
        print(f"ok  {base:12s} {text}")

    total = sum(
        os.path.getsize(os.path.join(args.out, f)) for f in os.listdir(args.out)
    )
    print(f"\n{len(jobs)} clips, {total / 1024:.0f} kB in {args.out}")
    if total > 1_400_000:
        print("WARNING: over ~1.4 MB, the default SPIFFS partition will not hold this.")
        print("         Install ffmpeg so clips become MP3, or use a bigger partition scheme.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
