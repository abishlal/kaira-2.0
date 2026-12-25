# Kaira models: speech-to-text (faster-whisper) and text-to-speech (Piper), CPU only.
# Pinned by digest for repeatable builds (see backend/Dockerfile for how to update).
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 MODEL_DIR=/models
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the model files into the image so the container starts offline.
ARG WHISPER_MODEL=small.en
ENV WHISPER_MODEL=${WHISPER_MODEL}
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8', download_root='/models/whisper')"
# The voice comes after Whisper, so switching it only downloads the new Piper model (about 60 MB).
ARG TTS_VOICE=en_US-ryan-medium
ENV TTS_VOICE=${TTS_VOICE}
RUN mkdir -p /models/piper && python -m piper.download_voices "${TTS_VOICE}" --data-dir /models/piper \
 && test -s "/models/piper/${TTS_VOICE}.onnx" && test -s "/models/piper/${TTS_VOICE}.onnx.json"

COPY server.py .
RUN useradd -m kaira && chown -R kaira /models
USER kaira

EXPOSE 9000
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=5 CMD curl -fs http://localhost:9000/health || exit 1
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "9000"]
