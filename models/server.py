"""Kaira models service.

POST /stt  body: raw PCM16 mono 16 kHz          -> {"text": str, "ms": int}
           ?hint=Kaira, Telegram: names to expect, so that they aren't mistaken for words that sound alike
POST /tts  json: {"text", "voice", "speed"}     -> raw PCM16 mono 24 kHz (header X-Sample-Rate)
POST /warm                                       -> runs both models once, so the next request is fast
GET  /voices                                     -> {"voices": [...]}
GET  /health
"""

import asyncio
import math
import os
import re
import threading
import time

import numpy as np
from fastapi import FastAPI, HTTPException, Request, Response
from piper import PiperVoice, SynthesisConfig
from pydantic import BaseModel
from scipy.signal import resample_poly
from starlette.concurrency import run_in_threadpool

from hearing import Hearing

MODEL_DIR = os.environ.get("MODEL_DIR", "/models")
CPU_THREADS = int(os.environ.get("CPU_THREADS", "4"))
STT_HINT = os.environ.get("STT_HINT", "")
TTS_VOICE = os.environ.get("TTS_VOICE", "en_US-ryan-medium")
OUT_RATE = 24000  # what the backend and dashboard play

hearing = Hearing(f"{MODEL_DIR}/parakeet", CPU_THREADS)
piper = PiperVoice.load(f"{MODEL_DIR}/piper/{TTS_VOICE}.onnx")

stt_lock = asyncio.Lock()
tts_lock = threading.Lock()

NOTHING = {"", "uh", "um", "mm", "hm", "hmm", "ah"}   # a cough, a breath, or someone who is still thinking


def _transcribe(pcm: bytes, hint: str = "") -> dict:
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    t0 = time.perf_counter()
    # Raise quiet speech (soft voice, distant mic) to a normal level.
    peak = float(np.abs(audio).max())
    if 0.002 < peak < 0.5:
        audio = audio * min(12.0, 0.7 / peak)
    text = hearing.text(audio, hint)
    if re.sub(r"[^\w ]", "", text).lower() in NOTHING:
        text = ""
    return {"text": text, "ms": int((time.perf_counter() - t0) * 1000)}


def _synthesize(text: str, speed: float) -> bytes:
    with tts_lock:
        chunks = list(piper.synthesize(text, SynthesisConfig(length_scale=piper.config.length_scale / speed)))
    if not chunks:  # nothing pronounceable, such as "..."
        return b""
    samples = np.concatenate([c.audio_float_array for c in chunks])
    rate = chunks[0].sample_rate
    if rate != OUT_RATE:
        g = math.gcd(OUT_RATE, rate)
        samples = resample_poly(samples, OUT_RATE // g, rate // g)
    samples = np.clip(samples, -1.0, 1.0)
    return (samples * 32767).astype(np.int16).tobytes()


# Run everything once. After sitting idle the first real request would otherwise take several times longer.
def _warm_up_stt() -> None:
    hearing.text(np.zeros(16000, dtype=np.float32))


def _warm_up_tts() -> None:
    _synthesize("Ready when you are.", 1.0)


_warm_up_stt()
_warm_up_tts()

app = FastAPI(title="kaira-models")


class TTSRequest(BaseModel):
    text: str
    voice: str = TTS_VOICE  # one voice is baked in; anything else falls back to it
    speed: float = 1.0


@app.get("/health")
def health():
    return {"ok": True, "stt": "parakeet-tdt-0.6b-v2", "tts": TTS_VOICE, "voices": 1}


@app.get("/voices")
def voices():
    return {"voices": [TTS_VOICE]}


@app.post("/stt")
async def stt(request: Request):
    body = await request.body()
    if len(body) < 3200:  # under 0.1 s
        return {"text": "", "ms": 0}
    async with stt_lock:
        if await request.is_disconnected():  # the user kept talking, so the backend dropped this one while it queued
            return {"text": "", "ms": 0}
        return await run_in_threadpool(_transcribe, body, request.query_params.get("hint", "")[:300] or STT_HINT)


@app.post("/warm")
async def warm():
    async with stt_lock:
        await run_in_threadpool(_warm_up_stt)
    await run_in_threadpool(_warm_up_tts)  # without the lock, so a question asked meanwhile needn't wait for the voice
    return {"ok": True}


@app.post("/tts")
async def tts(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "empty text")
    speed = min(max(req.speed, 0.5), 2.0)
    pcm = await run_in_threadpool(_synthesize, text, speed)
    return Response(pcm, media_type="application/octet-stream", headers={"X-Sample-Rate": str(OUT_RATE)})
