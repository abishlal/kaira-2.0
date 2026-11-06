"""Kaira models service.

POST /stt  body: raw PCM16 mono 16 kHz          -> {"text": str, "ms": int}
POST /tts  json: {"text", "voice", "speed"}     -> raw PCM16 mono 24 kHz (header X-Sample-Rate)
GET  /voices                                     -> {"voices": [...]}
GET  /health
"""

import os
import threading
import time

import numpy as np
import onnxruntime as ort
from fastapi import FastAPI, HTTPException, Request, Response
from faster_whisper import WhisperModel
from kokoro_onnx import Kokoro
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

MODEL_DIR = os.environ.get("MODEL_DIR", "/models")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small.en")
CPU_THREADS = int(os.environ.get("CPU_THREADS", "4"))

whisper = WhisperModel(
    WHISPER_MODEL,
    device="cpu",
    compute_type="int8",
    cpu_threads=CPU_THREADS,
    download_root=f"{MODEL_DIR}/whisper",
)
# Kokoro is fastest with a few threads; more threads contend and slow it down (measured: 4 -> ~1.1 s, default -> ~1.9 s).
_opts = ort.SessionOptions()
_opts.intra_op_num_threads = int(os.environ.get("TTS_THREADS", "4"))
_opts.inter_op_num_threads = 1
kokoro = Kokoro.from_session(
    ort.InferenceSession(f"{MODEL_DIR}/kokoro/kokoro-v1.0.onnx", _opts), f"{MODEL_DIR}/kokoro/voices-v1.0.bin"
)
VOICES = sorted(kokoro.get_voices())

stt_lock = threading.Lock()
tts_lock = threading.Lock()

# Whisper invents these on silence or noise.
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "thank you for watching.", "bye", "bye.", ".",
}


def _transcribe(pcm: bytes) -> dict:
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    t0 = time.perf_counter()
    with stt_lock:
        segments, _ = whisper.transcribe(
            audio,
            language="en",
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            hotwords="Kaira",
        )
        parts = [s.text.strip() for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
    text = " ".join(p for p in parts if p).strip()
    if text.lower() in HALLUCINATIONS:
        text = ""
    return {"text": text, "ms": int((time.perf_counter() - t0) * 1000)}


def _lang_for(voice: str) -> str:
    return "en-gb" if voice.startswith("b") else "en-us"


def _synthesize(text: str, voice: str, speed: float) -> bytes:
    with tts_lock:
        samples, _sr = kokoro.create(text, voice=voice, speed=speed, lang=_lang_for(voice))
    samples = np.clip(samples, -1.0, 1.0)
    return (samples * 32767).astype(np.int16).tobytes()


# Warm up both models so the first real request is fast.
_transcribe(np.zeros(16000, dtype=np.int16).tobytes())
_synthesize("Ready.", "af_heart" if "af_heart" in VOICES else VOICES[0], 1.0)

app = FastAPI(title="kaira-models")


class TTSRequest(BaseModel):
    text: str
    voice: str = "af_heart"
    speed: float = 1.0


@app.get("/health")
def health():
    return {"ok": True, "whisper": WHISPER_MODEL, "voices": len(VOICES)}


@app.get("/voices")
def voices():
    return {"voices": VOICES}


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
    if req.voice not in VOICES:
        raise HTTPException(400, f"unknown voice {req.voice}")
    speed = min(max(req.speed, 0.5), 2.0)
    pcm = await run_in_threadpool(_synthesize, text, req.voice, speed)
    return Response(pcm, media_type="application/octet-stream", headers={"X-Sample-Rate": "24000"})
