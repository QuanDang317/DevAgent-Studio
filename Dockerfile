# ==============================================================================
# Team AI Studio (Crew Studio) — Multi-Stage Production Dockerfile
# Stage 1: Build React + TypeScript + Vite frontend
# Stage 2: Lightweight Python 3.13 runtime with Git, optional FFmpeg & non-root user
# ==============================================================================

# ---------- Stage 1: Frontend Build ----------
FROM node:22-alpine AS frontend-builder

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ---------- Stage 2: Backend & Unified Runtime ----------
FROM python:3.13-slim AS runtime

ARG INSTALL_FFMPEG=1

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    APP_PORT=8899 \
    WORKSPACE_DIR=/app/workspace \
    CREW_SECRET_ENV_PATH=/app/data/secrets.env \
    CREW_ISOLATED_SECRETS=1

# Install minimal system dependencies (git for Worktree/Snapshot, curl for healthcheck, optional ffmpeg for Phase 4)
RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && if [ "$INSTALL_FFMPEG" = "1" ]; then apt-get install -y --no-install-recommends ffmpeg; fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# Copy backend application & compiled frontend assets
COPY backend/ /app/backend/
COPY --from=frontend-builder /build/frontend/dist /app/frontend/dist
COPY workspace/README.md /app/workspace/README.md

# Create persistent directories and run as non-root user for container security
RUN groupadd --gid 1000 crewuser \
    && useradd --uid 1000 --gid crewuser --shell /bin/bash --create-home crewuser \
    && mkdir -p /app/data /app/workspace \
    && chown -R crewuser:crewuser /app

USER crewuser

EXPOSE 8899

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${APP_PORT}/api/health || exit 1

CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${APP_PORT:-8899}"]
