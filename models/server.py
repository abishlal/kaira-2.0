"""Kaira models service.

POST /stt  body: raw PCM16 mono 16 kHz          -> {"text": str, "ms": int}
POST /tts  json: {"text", "voice", "speed"}     -> raw PCM16 mono 24 kHz (header X-Sample-Rate)
GET  /voices                                     -> {"voices": [...]}
GET  /health
"""

import math
import os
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

whisper = WhisperModel(
    WHISPER_MODEL,
    device="cpu",
    compute_type="int8",
    cpu_threads=CPU_THREADS,
    download_root=f"{MODEL_DIR}/whisper",
)
piper = PiperVoice.load(f"{MODEL_DIR}/piper/{TTS_VOICE}.onnx")

stt_lock = threading.Lock()
tts_lock = threading.Lock()

# Whisper invents these on silence or noise.
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "thank you for watching.", "bye", "bye.", ".",
}


def _whisper_text(audio: np.ndarray, vad: bool) -> str:
    segments, _ = whisper.transcribe(
        audio,
        language="en",
        beam_size=1,
        vad_filter=vad,
        vad_parameters={"threshold": 0.35, "min_speech_duration_ms": 150} if vad else None,
        condition_on_previous_text=False,
        initial_prompt=STT_HINT or None,
        without_timestamps=True,
    )
    return " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.6).strip()


def _transcribe(pcm: bytes) -> dict:
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    t0 = time.perf_counter()
    # Raise quiet speech (soft voice, distant mic) to a normal level: the voice filter would drop it as silence.
    peak = float(np.abs(audio).max())
    if 0.002 < peak < 0.5:
        audio = audio * min(12.0, 0.7 / peak)
    with stt_lock:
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


# Warm up both models so the first real request is fast.
_transcribe(np.zeros(16000, dtype=np.int16).tobytes())
_synthesize("Ready.", 1.0)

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
    return await run_in_threadpool(_transcribe, body)


@app.post("/tts")
async def tts(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "empty text")
    speed = min(max(req.speed, 0.5), 2.0)
    pcm = await run_in_threadpool(_synthesize, text, speed)
    return Response(pcm, media_type="application/octet-stream", headers={"X-Sample-Rate": str(OUT_RATE)})
