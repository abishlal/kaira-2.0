# Kaira's desk. Build context is the repo root. The base image is pinned like in backend/Dockerfile.
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app/desk
COPY desk/requirements.txt .
RUN pip install -r requirements.txt
# The same user number as in Kaira's container, because the socket files are for their owner only.
RUN useradd -m -u 1000 desk && mkdir -p /data && chown -R desk /data
COPY desk/*.py server/link.py ./
COPY agents/ /app/agents/
# One folder for each socket file: Kaira's and every agent's.
RUN cd /app/agents && for a in kaira */; do mkdir -p "/run/desk/$a"; done && chown -R desk /run/desk
USER desk
CMD ["python", "main.py"]

# ---- Tests (never shipped): docker build -f desk/Dockerfile --target test -t desk-test . && docker run --rm desk-test
FROM runtime AS test
USER root
RUN pip install pytest==9.2.0
COPY desk/tests/ ./tests/
USER desk
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
