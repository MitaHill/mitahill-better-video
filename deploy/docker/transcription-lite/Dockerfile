FROM node:20-alpine AS frontend-build

WORKDIR /frontend
COPY app/WebUI/package.json app/WebUI/package-lock.json ./
RUN npm ci
COPY app/WebUI/vite.config.js app/WebUI/index.html ./
COPY app/WebUI/public ./public
COPY app/WebUI/src ./src
ARG GIT_SHA=unknown
RUN VITE_TRANSCRIPTION_LITE=1 GIT_SHA="$GIT_SHA" npm run build

FROM python:3.10-slim-trixie

ENV BETTERVIDEO_TRANSCRIPTION_LITE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /workspace
RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates ffmpeg && \
    rm -rf /var/lib/apt/lists/*

COPY deploy/docker/transcription-lite/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && \
    rm /tmp/requirements.txt && \
    groupadd --gid 10001 bettervideo && \
    useradd --uid 10001 --gid bettervideo --no-create-home bettervideo && \
    install -d -m 0700 -o bettervideo -g bettervideo /workspace/storage

COPY app/main.py ./app/main.py
COPY app/src ./app/src
COPY --from=frontend-build /frontend/dist ./app/WebUI/dist

USER bettervideo
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s CMD python -c 'import json, urllib.request; result = json.load(urllib.request.urlopen("http://127.0.0.1:8501/api/health", timeout=3)); assert result["db"] == "ok" and result["worker"] == "running"'
CMD ["python", "app/main.py"]
