"""End-to-end test of the backend, with a fake Sarvam server in the same process.

    pip install fastapi uvicorn httpx
    python tests/e2e_test.py            # 14 checks, no Sarvam key needed

It starts two real HTTP servers (a fake Sarvam on :8100 and the backend on
:8200), then drives the backend exactly like the ESP32 does.

Runs the real FastAPI app (no mocks inside it) over real HTTP, so this exercises
the routing, device key, alarm/time intents, streaming LLM -> sentence TTS,
MP3 conversion, and the clip bundle exactly as the ESP32 would see them.
"""

import asyncio
import base64
import importlib.util
import io
import json
import os
import struct
import sys
import wave
from datetime import datetime
from zoneinfo import ZoneInfo

# ffmpeg on PATH is optional: without it the backend falls back to WAV replies.
if os.environ.get("EXTRA_PATH"):
    os.environ["PATH"] = os.environ["EXTRA_PATH"] + ":" + os.environ.get("PATH", "")
os.environ.update(
    SARVAM_API_KEY="test-key",
    DEVICE_KEY="testdevice123",
    SARVAM_BASE_URL="http://127.0.0.1:8100",
    TIMEZONE="Asia/Kolkata",
    TTS_SAMPLE_RATE="16000",
)

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from starlette.responses import StreamingResponse

# ---------------------------------------------------------------- fake Sarvam
STATE = {"transcript": "", "llm": ""}
fake = FastAPI()


def make_wav(seconds=0.35, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        # a quiet tone so the file is valid PCM, not silence-only
        frames = bytearray()
        for i in range(int(rate * seconds)):
            v = int(3000 * ((i % 40) / 20.0 - 1))
            frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))
    return buf.getvalue()


@fake.post("/speech-to-text")
async def fake_stt(request: Request):
    await request.body()
    return {"transcript": STATE["transcript"]}


@fake.post("/v1/chat/completions")
async def fake_chat(request: Request):
    body = await request.json()
    text = STATE["llm"]
    if not body.get("stream"):
        return {"choices": [{"message": {"content": text}}]}

    async def gen():
        piece = ""
        for ch in text:
            piece += ch
            if ch in "।?!\n" or len(piece) > 8:
                yield "data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}) + "\n\n"
                piece = ""
                await asyncio.sleep(0)
        if piece:
            yield "data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@fake.post("/text-to-speech")
async def fake_tts(request: Request):
    body = await request.json()
    rate = int(body.get("speech_sample_rate", 16000))
    return {"audios": [base64.b64encode(make_wav(0.35, rate)).decode()]}


# ---------------------------------------------------------------- real backend
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "bmain", os.path.join(HERE, "..", "backend", "main.py")
)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)

BASE = "http://127.0.0.1:8200"
KEY = {"X-Device-Key": "testdevice123"}
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS  " if ok else "FAIL  ") + name + ((" | " + detail) if detail else ""))


def is_mp3(data: bytes) -> bool:
    """MPEG audio frame sync: 11 set bits at the start of the first frame."""
    return len(data) > 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0


def parse_bundle(body: bytes):
    assert body[:3] == b"XC1", "bad magic"
    fmt = "mp3" if body[3] == 1 else "wav"
    i, files = 4, {}
    while i + 2 <= len(body):
        nlen = int.from_bytes(body[i:i + 2], "little")
        i += 2
        if nlen == 0 or nlen > 32:
            break
        name = body[i:i + nlen].decode()
        i += nlen
        dlen = int.from_bytes(body[i:i + 4], "little")
        i += 4
        if dlen == 0:
            break
        files[name] = body[i:i + dlen]
        i += dlen
    return fmt, files, len(body) - i


async def wait_up(url, tries=100):
    async with httpx.AsyncClient() as c:
        for _ in range(tries):
            try:
                r = await c.get(url)
                if r.status_code < 500:
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.1)
    return False


async def main():
    servers = []
    for app, port in ((fake, 8100), (backend.app, 8200)):
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        servers.append(asyncio.create_task(srv.serve()))

    ok = await wait_up(BASE + "/health") and await wait_up("http://127.0.0.1:8100/docs")
    check("servers up", ok)
    if not ok:
        return

    wav = make_wav(1.0)
    async with httpx.AsyncClient(timeout=60) as c:
        # 1. health
        r = await c.get(BASE + "/health")
        h = r.json()
        check("GET /health", r.status_code == 200 and h["ok"] and h["key_set"] and h["device_key_set"], str(h))

        # 2. auth
        r = await c.post(BASE + "/ask", content=wav, headers={"Content-Type": "audio/wav"})
        check("POST /ask without key -> 401", r.status_code == 401, f"got {r.status_code}")
        r = await c.post(BASE + "/ask", content=b"x" * 10, headers={**KEY, "Content-Type": "audio/wav"})
        check("POST /ask with tiny body -> 400", r.status_code == 400, f"got {r.status_code}")

        # 3. time question -> server clock
        STATE["transcript"] = "somoy koto"
        r = await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        want = f"{now.hour:02d}{now.minute:02d}"
        check(
            "time question answered from clock",
            r.status_code == 200 and r.headers.get("x-intent") == "tell_time"
            and r.headers.get("x-time-hhmm") == want and len(r.content) > 1000,
            f"intent={r.headers.get('x-intent')} hhmm={r.headers.get('x-time-hhmm')} want={want} bytes={len(r.content)}",
        )

        # 4. alarm intent
        STATE["transcript"] = "10:51 am e alarm set koro"
        r = await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        epoch = r.headers.get("x-alarm-epoch")
        ok_alarm = r.status_code == 200 and r.headers.get("x-intent") == "set_alarm" and epoch
        detail = f"intent={r.headers.get('x-intent')} epoch={epoch}"
        if epoch:
            when = datetime.fromtimestamp(int(epoch), ZoneInfo("Asia/Kolkata"))
            ok_alarm = ok_alarm and when.hour == 10 and when.minute == 51
            detail += f" -> {when:%d/%m %H:%M}"
        check("alarm intent + epoch header", ok_alarm, detail)

        # 5. cancel alarm
        STATE["transcript"] = "alarm bondho koro"
        r = await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        check("cancel alarm intent", r.headers.get("x-intent") == "cancel_alarm", r.headers.get("x-intent", ""))

        # 6. normal question: streamed LLM -> per-sentence TTS -> mp3
        STATE["transcript"] = "kal abohawa kemon hobe"
        STATE["llm"] = "কাল আবহাওয়া ভালো থাকবে। আকাশ পরিষ্কার থাকবে।"
        r = await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        ctype = r.headers.get("content-type", "")
        check(
            "streamed answer -> mp3 reply",
            r.status_code == 200 and "mpeg" in ctype and is_mp3(r.content),
            f"ctype={ctype} bytes={len(r.content)} head={r.content[:3]!r}",
        )
        from urllib.parse import unquote
        reply = unquote(r.headers.get("x-reply", ""))
        check("reply text is Bangla", "।" in reply and not any(ch.isascii() and ch.isalpha() for ch in reply), reply[:60])

        # 6b. the joined MP3 frames must decode as ONE playable stream
        import shutil
        import subprocess
        if "mpeg" in ctype and shutil.which("ffmpeg"):
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                out_path = tmp.name
            dec = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-i", "pipe:0", "-f", "wav", out_path],
                input=r.content, capture_output=True, timeout=30,
            )
            secs = 0.0
            if dec.returncode == 0:
                with wave.open(out_path, "rb") as w:
                    secs = w.getnframes() / w.getframerate()
            os.unlink(out_path)
            check("concatenated mp3 decodes (2 sentences ~0.7 s)",
                  dec.returncode == 0 and 0.6 <= secs <= 0.9,
                  f"{secs:.2f}s rc={dec.returncode} {dec.stderr[:80]!r}")

        # 6c. our own server-side overhead (no network/model latency here)
        t0 = asyncio.get_event_loop().time()
        await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        dt = asyncio.get_event_loop().time() - t0
        check("backend overhead per turn < 0.5 s", dt < 0.5, f"{dt * 1000:.0f} ms")

        # 7. Bangla guard: English answer must not reach TTS
        STATE["llm"] = "The weather tomorrow will be sunny and warm."
        r = await c.post(BASE + "/ask", content=wav, headers={**KEY, "Content-Type": "audio/wav"})
        reply = unquote(r.headers.get("x-reply", ""))
        check("bangla guard replaced english", "বুঝতে পারিনি" in reply, reply[:50])

        # 8. clip bundle
        r = await c.get(BASE + "/clips.bin", params={"key": "testdevice123"})
        clips_body = r.content
        fmt, files, leftover = parse_bundle(clips_body)
        mp3_ok = all(is_mp3(f) for f in files.values()) if fmt == "mp3" else True
        check(
            "clip bundle (83 clips, parsed, no leftover)",
            r.status_code == 200 and len(files) == 83 and leftover == 0 and mp3_ok,
            f"fmt={fmt} count={len(files)} leftover={leftover} total={len(r.content)//1024}kB mp3_ok={mp3_ok}",
        )
        check("clip bundle needs the key", (await c.get(BASE + "/clips.bin")).status_code == 401)

        # 9. tts preview endpoint
        r = await c.get(BASE + "/tts", params={"text": "আমার নাম জেসন"})
        check("GET /tts preview", r.status_code == 200 and len(r.content) > 1000, f"{len(r.content)} bytes")

        # 10. clip cache is reused (second call must be fast)
        t0 = asyncio.get_event_loop().time()
        r2 = await c.get(BASE + "/clips.bin", params={"key": "testdevice123"})
        dt = asyncio.get_event_loop().time() - t0
        check("clip bundle cached", r2.content == clips_body and dt < 2.0,
              f"{dt:.2f}s status={r2.status_code} len1={len(clips_body)} len2={len(r2.content)} same={r2.content == clips_body}")

    for srv in servers:
        srv.cancel()
    await asyncio.gather(*servers, return_exceptions=True)

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


sys.exit(asyncio.run(main()))
