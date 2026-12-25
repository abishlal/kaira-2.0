"""End-to-end test without a microphone.

Synthesizes speech with the models service, streams it to /ws like the dashboard's mic would,
and prints every event. Run inside the backend container:

    docker compose exec -T backend python tests/e2e.py "what is two plus two"
    docker compose exec -T backend python tests/e2e.py --text "hello"        # skip audio, type instead
    docker compose exec -T backend python tests/e2e.py --mode handsfree "..."  # no wake word
"""

import argparse
import asyncio
import json
import time
import wave

import httpx
import numpy as np
import websockets
from scipy.signal import resample_poly

MODELS = "http://models:9000"
WS = "ws://localhost:8000/ws"
API = "http://localhost:8000/api"


def tts16k(text: str) -> np.ndarray:
    r = httpx.post(f"{MODELS}/tts", json={"text": text, "voice": "am_michael", "speed": 1.0}, timeout=60)
    r.raise_for_status()
    pcm24 = np.frombuffer(r.content, dtype=np.int16).astype(np.float32)
    pcm = np.clip(resample_poly(pcm24, 2, 3), -32768, 32767).astype(np.int16)
    loud = np.flatnonzero(np.abs(pcm) > 300)
    return pcm[: loud[-1] + 1] if len(loud) else pcm  # end exactly where the voice ends, for the timing below


def silence(seconds: float) -> np.ndarray:
    return (np.random.randn(int(16000 * seconds)) * 30).astype(np.int16)  # faint room noise


async def stream(ws, audio: np.ndarray) -> None:
    """Send audio at the speed a real mic would."""
    start = time.perf_counter()
    for i in range(0, len(audio), 1280):
        await ws.send(audio[i:i + 1280].tobytes())
        await asyncio.sleep(max(0, start + (i + 1280) / 16000 - time.perf_counter()))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="?", default="What is two plus two?")
    ap.add_argument("--mode", default="wake", choices=["wake", "handsfree", "ptt"])
    ap.add_argument("--text", help="send typed text instead of audio")
    ap.add_argument("--out", default="/tmp/kaira-reply.wav")
    ap.add_argument("--barge", help="say this while Kaira is speaking, to test interrupting")
    args = ap.parse_args()

    old_mode = httpx.get(f"{API}/settings").json()["mode"]
    httpx.post(f"{API}/settings", json={"mode": args.mode})

    reply = bytearray()
    t0 = time.perf_counter()
    events: list[str] = []
    asked_at = first_audio_at = None
    async with websockets.connect(WS, max_size=None) as ws:
        hello = json.loads(await ws.recv())
        print(f"hello: claude={hello['claude']} models={hello['models']} wake_ok={hello['wake_ok']}")

        async def feed() -> None:
            nonlocal asked_at
            if args.text:
                await ws.send(json.dumps({"type": "text", "text": args.text}))
                return
            parts = [silence(0.6)]
            if args.mode == "wake":
                parts += [tts16k("Hey Jarvis."), silence(0.5)]
            parts += [tts16k(args.question)]
            audio = np.concatenate(parts)
            print(f"streaming {len(audio) / 16000:.1f}s of audio")
            if args.mode == "ptt":
                await ws.send(json.dumps({"type": "ptt", "down": True}))
            await stream(ws, audio)
            asked_at = time.perf_counter()
            if args.mode == "ptt":
                await ws.send(json.dumps({"type": "ptt", "down": False}))
            # keep "mic" alive with silence until the reply is done
            barge_audio = np.concatenate([tts16k(args.barge), silence(1.6)]) if args.barge else None
            while True:
                if barge_audio is not None and speaking.is_set():
                    await asyncio.sleep(1.0)  # let Kaira talk for a moment first
                    print(f"{time.perf_counter() - t0:6.2f}s  >>> interrupting: {args.barge!r}")
                    await stream(ws, barge_audio)
                    barge_audio = None
                await ws.send(silence(0.08).tobytes())
                await asyncio.sleep(0.08)

        speaking = asyncio.Event()
        feeder = asyncio.create_task(feed())
        try:
            async for msg in ws:
                dt = time.perf_counter() - t0
                if isinstance(msg, bytes):
                    if first_audio_at is None:
                        first_audio_at = time.perf_counter()
                        await ws.send(json.dumps({"type": "playback_started"}))
                    reply.extend(msg)
                    continue
                m = json.loads(msg)
                if m["type"] == "widget":
                    continue
                if m["type"] == "transcript" and not m["final"]:
                    continue
                events.append(m["type"])
                print(f"{dt:6.2f}s  {json.dumps(m)[:200]}")
                if m["type"] == "state" and m["value"] == "speaking":
                    speaking.set()
                if m["type"] == "audio_end":
                    await ws.send(json.dumps({"type": "playback_done"}))
                if m["type"] == "state" and m["value"] == "idle" and "audio_end" in events:
                    break
                if m["type"] == "state" and m["value"] == "idle" and dt > 40:
                    break
        finally:
            feeder.cancel()
    httpx.post(f"{API}/settings", json={"mode": old_mode})

    with wave.open(args.out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(bytes(reply))
    if asked_at and first_audio_at:
        print(f"reply started {first_audio_at - asked_at:.2f}s after the question ended")
    print(f"reply audio: {len(reply) / 2 / 24000:.1f}s -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
