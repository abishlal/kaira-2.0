"""Kaira models service.

POST /stt  body: raw PCM16 mono 16 kHz          -> {"text": str, "ms": int}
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
from faster_whisper import WhisperModel
from piper import PiperVoice, SynthesisConfig
from pydantic import BaseModel
from scipy.signal import resample_poly
from starlette.concurrency import run_in_threadpool

MODEL_DIR = os.environ.get("MODEL_DIR", "/models")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small.en")
CPU_THREADS = int(os.environ.get("CPU_THREADS", "4"))
STT_HINT = os.environ.get("STT_HINT", "")
TTS_VOICE = os.environ.get("TTS_VOICE", "en_US-ryan-medium")
OUT_RATE = 24000  # what the backend and dashboard play

# Whisper's encoder always works on a 30 s window, so a 2 s question costs as much as a 30 s one. Encoding only the
# part that holds speech is about 5x faster. With too little room after the speech it starts repeating itself, hence
# the margin, the minimum and the retry in _whisper_text. Sizes are in 10 ms frames.
FULL_WINDOW = 3000
RETRY_WINDOW = 1500
MIN_WINDOW = 800
WINDOW_MARGIN = 200
TEMPERATURES = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]  # Whisper's own list: it moves on to the next one when it gets stuck


class ShortWindowWhisper(WhisperModel):
    window = FULL_WINDOW  # set before each transcribe call, under stt_lock

    def encode(self, features: np.ndarray):
        return super().encode(np.ascontiguousarray(features[..., : self.window]))


whisper = ShortWindowWhisper(
    WHISPER_MODEL,
    device="cpu",
    compute_type="int8",
    cpu_threads=CPU_THREADS,
    download_root=f"{MODEL_DIR}/whisper",
)
piper = PiperVoice.load(f"{MODEL_DIR}/piper/{TTS_VOICE}.onnx")

stt_lock = asyncio.Lock()
tts_lock = threading.Lock()

# Whisper invents these on silence or noise.
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "thank you for watching.", "bye", "bye.", ".",
}


def _repeats_itself(text: str) -> bool:
    """True if the text ends in the same words twice ("yes yes", "what time is it? what time is it?")."""
    words = re.findall(r"[\w']+", text.lower())
    n = len(words)
    for size in range(1, n // 2 + 1):
        if words[n - size:] != words[n - 2 * size: n - size]:
            continue
        # One or two repeated words inside a longer sentence can be real speech ("it was very very").
        if size >= 3 or n == 2 * size or words[n - 3 * size: n - 2 * size] == words[n - size:]:
            return True
    return False


def _whisper_text(audio: np.ndarray, vad: bool) -> str:
    seconds = len(audio) / 16000
    needed = max(MIN_WINDOW, int(seconds * 100) + WINDOW_MARGIN)
    if needed < RETRY_WINDOW:
        windows = [needed, RETRY_WINDOW]
    elif needed < FULL_WINDOW:
        windows = [needed, FULL_WINDOW]
    else:
        windows = [FULL_WINDOW]
    limit = min(200, 20 + int(seconds * 12))
    text = ""
    for window in windows:
        last = window == windows[-1]
        whisper.window = window
        segments, _ = whisper.transcribe(
            audio,
            language="en",
            beam_size=1,
            # The first try is kept short and quick; the last one has all of Whisper's own means against repeating.
            temperature=TEMPERATURES if last else 0.0,
            max_new_tokens=None if last else limit,
            vad_filter=vad,
            vad_parameters={"threshold": 0.35, "min_speech_duration_ms": 150} if vad else None,
            condition_on_previous_text=False,
            initial_prompt=STT_HINT or None,
            without_timestamps=True,
        )
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.6).strip()
        # Text that was cut off is incomplete or a repetition. CTranslate2 stops at about half of max_new_tokens.
        cut_off = any(len(s.tokens) >= limit // 2 for s in segments)
        if not cut_off and not _repeats_itself(text):
            break
    return text


def _transcribe(pcm: bytes) -> dict:
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    t0 = time.perf_counter()
    # Raise quiet speech (soft voice, distant mic) to a normal level: the voice filter would drop it as silence.
    peak = float(np.abs(audio).max())
    if 0.002 < peak < 0.5:
        audio = audio * min(12.0, 0.7 / peak)
    text = _whisper_text(audio, vad=True)
    # The backend already judged this to be speech, so if the filter removed everything, try once without it.
    if not text and float(np.sqrt(np.mean(audio**2))) > 0.01:
        text = _whisper_text(audio, vad=False)
    if text.lower() in HALLUCINATIONS:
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
    silence = np.zeros(16000, dtype=np.float32)
    _whisper_text(silence, vad=True)   # the voice filter; it drops the silence, so Whisper itself doesn't run here
    _whisper_text(silence, vad=False)  # Whisper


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
    return {"ok": True, "whisper": WHISPER_MODEL, "tts": TTS_VOICE, "voices": 1}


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
        return await run_in_threadpool(_transcribe, body)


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
