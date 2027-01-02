# Kaira models: speech-to-text (Parakeet) and text-to-speech (Piper), CPU only.
# Pinned by digest for repeatable builds (see backend/Dockerfile for how to update).
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 MODEL_DIR=/models
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/* && useradd -m kaira

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the model files into the image so the container starts offline.
# Speech-to-text: NVIDIA's Parakeet TDT 0.6B v2, converted to ONNX by istupakov, licence CC-BY-4.0. About 650 MB.
RUN set -e; mkdir -p /models/parakeet; cd /models/parakeet; \
    from=https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45; \
    for f in vocab.txt nemo128.onnx decoder_joint-model.int8.onnx encoder-model.int8.onnx; do \
      curl -fsSL --retry 5 -o $f $from/$f; done; \
    printf '%s  %s\n' \
      ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d vocab.txt \
      52a876971ab68a567d3654ae5790234601146ca2808381204e00fdc5b99a3c07 nemo128.onnx \
      097d6c656ab40d266b8030c369a4d836934cb7f3aaea7b8827a37784a1b6ee19 decoder_joint-model.int8.onnx \
      4aa078000b297e76b2620d1d07becfb1fd612971845fd3e27fcca35e9114d89d encoder-model.int8.onnx | sha256sum -c -
# The voice comes after it, so switching it only downloads the new Piper model (about 60 MB).
ARG TTS_VOICE=en_US-ryan-medium
ENV TTS_VOICE=${TTS_VOICE}
RUN mkdir -p /models/piper && python -m piper.download_voices "${TTS_VOICE}" --data-dir /models/piper \
 && test -s "/models/piper/${TTS_VOICE}.onnx" && test -s "/models/piper/${TTS_VOICE}.onnx.json"

COPY server.py hearing.py ./
USER kaira

EXPOSE 9000
HEALTHCHECK --interval=10s --timeout=5s --start-period=90s --retries=5 CMD curl -fs http://localhost:9000/health || exit 1
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "9000"]
