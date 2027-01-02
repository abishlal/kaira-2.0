# Kaira backend + dashboard. Build context is the repo root (see docker-compose.yml).
# Base images are pinned by digest so rebuilds are repeatable. To update: pull the new tag,
# `docker buildx imagetools inspect <image>` and paste the new digest.

# ---- 1. Build the dashboard ----
FROM node:22-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS web
WORKDIR /web
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

# ---- 2. Backend (what runs) ----
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS runtime
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt .
RUN pip install -r requirements.txt

# The Agent SDK ships the Claude Code CLI; expose it as `claude` for logging in.
RUN ln -s "$(python -c 'import claude_agent_sdk, os; print(os.path.join(os.path.dirname(claude_agent_sdk.__file__), "_bundled", "claude"))')" /usr/local/bin/claude

RUN useradd -m kaira && mkdir -p /data /app/workspace /home/kaira/.claude \
 && chown -R kaira /data /app /home/kaira
# Needs backend/vad/silero_vad.onnx, downloaded on the host first (GitHub release downloads can fail inside Docker):
# https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/silero_vad.onnx
COPY --chown=kaira backend/ ./
# The agents run from this image too, each in a container of its own: python agents/runner.py <agent>
COPY agents/ ./agents/
COPY --from=web --chown=kaira /web/dist ./static
# With --build-arg PERSONA=/app/persona.md, Kaira uses these instructions instead of the ones in the workspace folder. A
# server gets them together with the program that way.
COPY workspace/CLAUDE.md ./persona.md
ARG PERSONA=

USER kaira
ENV KAIRA_DATA=/data KAIRA_WORKSPACE=/app/workspace KAIRA_STATIC=/app/static \
    KAIRA_PERSONA=$PERSONA CLAUDE_CONFIG_DIR=/home/kaira/.claude DISABLE_AUTOUPDATER=1
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s CMD curl -fs http://localhost:8000/api/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

# ---- 3. Tests (never shipped): docker build -f backend/Dockerfile --target test -t kaira-test . && docker run --rm kaira-test
FROM runtime AS test
USER root
RUN pip install pytest==9.2.0
USER kaira
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
