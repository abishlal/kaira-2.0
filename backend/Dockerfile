# Kaira backend + dashboard. Build context is the repo root (see docker-compose.yml).

# ---- 1. Build the dashboard ----
FROM node:22-slim AS web
WORKDIR /web
COPY dashboard/package.json dashboard/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

# ---- 2. Backend ----
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt .
# openwakeword pins tflite-runtime on Linux; we use its ONNX models, so install it without deps.
RUN pip install -r requirements.txt && pip install --no-deps openwakeword==0.6.0
RUN python -c "import openwakeword.utils as u; u.download_models(['hey_jarvis'])"

# The Agent SDK ships the Claude Code CLI; expose it as `claude` for logging in.
RUN ln -s "$(python -c 'import claude_agent_sdk, os; print(os.path.join(os.path.dirname(claude_agent_sdk.__file__), "_bundled", "claude"))')" /usr/local/bin/claude

RUN useradd -m kaira && mkdir -p /data /app/workspace /home/kaira/.claude \
 && chown -R kaira /data /app /home/kaira
COPY --chown=kaira backend/ ./
COPY --from=web --chown=kaira /web/dist ./static

USER kaira
ENV KAIRA_DATA=/data KAIRA_WORKSPACE=/app/workspace KAIRA_STATIC=/app/static \
    CLAUDE_CONFIG_DIR=/home/kaira/.claude DISABLE_AUTOUPDATER=1
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s CMD curl -fs http://localhost:8000/api/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
