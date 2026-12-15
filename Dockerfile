# syntax=docker/dockerfile:1
# Versions are pinned: Python here, torch below, the rest in requirements.txt (deploy/pin-versions.sh updates them).
# The tag stays the same while Debian security fixes land in it: deploy.sh --fresh pulls them.
FROM python:3.12.16-slim-trixie

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models/hf YOLO_CONFIG_DIR=/models/yolo
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 sqlite3 && rm -rf /var/lib/apt/lists/*

# CPU-only PyTorch: much smaller than the default CUDA build, a VPS has no GPU anyway
RUN pip install torch==2.15.0+cpu torchvision==0.29.2+cpu --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && pip check

WORKDIR /app
COPY app/ /app/

# Download model weights at build time so the container starts fast and works offline
ARG EMBEDDER=dinov3
ENV EMBEDDER=${EMBEDDER}
# The Hugging Face token arrives as a build secret (see docker-compose.yml):
# it is used only during this step and is not stored in the image, its history or the build log.
RUN --mount=type=secret,id=hf_token,required=false \
    HF_TOKEN="$(cat /run/secrets/hf_token 2>/dev/null || true)"; \
    if [ "$EMBEDDER" = "dinov3" ] && [ -z "$HF_TOKEN" ]; then \
      echo "EMBEDDER=dinov3 needs HF_TOKEN in .env (or set EMBEDDER=dinov2)"; exit 1; fi && \
    mkdir -p /models && cd /models && \
    HF_TOKEN="$HF_TOKEN" python -c "import sys; sys.path.insert(0,'/app'); from embedders import get_embedder; get_embedder()" && \
    python -c "from ultralytics import YOLO; YOLO('/models/yolo11s.pt')"
ENV DETECTOR_WEIGHTS=/models/yolo11s.pt

# Run as an unprivileged user. Its uid must own ./data on the host:
# deploy.sh puts the server user's uid into .env as APP_UID.
# Only /models/yolo (ultralytics writes settings.json there on import) is writable;
# the model weights and the Hugging Face cache stay read-only.
ARG APP_UID=1000
RUN useradd --uid ${APP_UID} --create-home --shell /usr/sbin/nologin app && \
    mkdir -p /models/yolo /data && chown -R app:app /models/yolo /data
USER app
# Weights are baked in: never contact Hugging Face at runtime (also no token needed there)
ENV HF_HUB_OFFLINE=1

# One process only: the matching index and the worker thread live in memory.
# No access log: request lines hold the private links (/r/<token>) and visitors' IP addresses.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-access-log"]
