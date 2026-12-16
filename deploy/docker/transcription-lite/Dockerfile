FROM node:20-alpine AS frontend-build

WORKDIR /frontend
COPY app/WebUI/package.json app/WebUI/package-lock.json ./
RUN npm ci
COPY app/WebUI/vite.config.js app/WebUI/index.html ./
COPY app/WebUI/public ./public
COPY app/WebUI/src ./src
ARG GIT_SHA=unknown
RUN VITE_TRANSCRIPTION_LITE=1 GIT_SHA="$GIT_SHA" npm run build

FROM debian:trixie-slim AS whisper-rknn-build

ARG WHISPER_CPP_SHA=c331e9ca30b539cb5104150cabd654b6d6cd011c
ARG ROCKET_USERSPACE_SHA=12254e48d965abe50b643109f14f9e0f318eeac6
ARG RKNPU_SUBMIT_SHA=77d27cab84b8ae9b29623230a4fb9413330f56d7
ARG GGML_ROCKET_SHA=320772147108a50630d6cbcb6cbf6e2d48cf68b2

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      build-essential ca-certificates cmake git libdrm-dev pkg-config && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git init whisper.cpp && \
    git -C whisper.cpp remote add origin https://github.com/ggml-org/whisper.cpp.git && \
    git -C whisper.cpp fetch --depth 1 origin "$WHISPER_CPP_SHA" && \
    git -C whisper.cpp checkout FETCH_HEAD && \
    git init rocket-userspace && \
    git -C rocket-userspace remote add origin https://github.com/gregordinary/rocket-userspace.git && \
    git -C rocket-userspace fetch --depth 1 origin "$ROCKET_USERSPACE_SHA" && \
    git -C rocket-userspace checkout FETCH_HEAD && \
    git init rknpu-submit && \
    git -C rknpu-submit remote add origin https://github.com/gregordinary/rknpu-submit.git && \
    git -C rknpu-submit fetch --depth 1 origin "$RKNPU_SUBMIT_SHA" && \
    git -C rknpu-submit checkout FETCH_HEAD && \
    git init ggml-rocket && \
    git -C ggml-rocket remote add origin https://github.com/gregordinary/ggml-rocket.git && \
    git -C ggml-rocket fetch --depth 1 origin "$GGML_ROCKET_SHA" && \
    git -C ggml-rocket checkout FETCH_HEAD

RUN cmake -S rknpu-submit -B build-rknpu \
      -DCMAKE_BUILD_TYPE=Release \
      -DROCKETNPU_INCLUDE_DIR=/src/rocket-userspace/include && \
    cmake --build build-rknpu -j"$(nproc)" && \
    cmake -S rocket-userspace -B build-rocket \
      -DCMAKE_BUILD_TYPE=Release \
      -DROCKETNPU_PROVIDER=external \
      -DROCKETNPU_PROVIDER_LIB=/src/build-rknpu/librknpu-submit.a \
      -DROCKETNPU_BUILD_TESTS=OFF && \
    cmake --build build-rocket -j"$(nproc)" && \
    cmake --install build-rocket --prefix /opt/rknn-whisper && \
    cmake -S whisper.cpp -B whisper.cpp/build \
      -DCMAKE_BUILD_TYPE=Release \
      -DGGML_BACKEND_DL=ON \
      -DBUILD_SHARED_LIBS=ON \
      -DGGML_CPU_REPACK=OFF \
      -DGGML_NATIVE=OFF \
      -DWHISPER_BUILD_TESTS=OFF \
      -DWHISPER_BUILD_EXAMPLES=ON \
      -DCMAKE_INSTALL_PREFIX=/opt/rknn-whisper && \
    cmake --build whisper.cpp/build --target whisper-cli -j"$(nproc)" && \
    install -d /opt/rknn-whisper/bin /opt/rknn-whisper/lib && \
    install -m 0755 whisper.cpp/build/bin/whisper-cli /opt/rknn-whisper/bin/whisper-cli && \
    cp -a whisper.cpp/build/bin/lib*.so* /opt/rknn-whisper/lib/ && \
    cmake -S ggml-rocket -B build-ggml-rocket \
      -DCMAKE_BUILD_TYPE=Release \
      -DGGML_ROCKET_DL=ON \
      -DHOST_DIR=/src/whisper.cpp \
      -DCMAKE_PREFIX_PATH=/opt/rknn-whisper && \
    cmake --build build-ggml-rocket -j"$(nproc)" && \
    install -m 0755 build-ggml-rocket/libggml-rocket.so /opt/rknn-whisper/lib/libggml-rocket.so

FROM python:3.10-slim-trixie

ENV BETTERVIDEO_TRANSCRIPTION_LITE=1 \
    WHISPER_CPP_BIN=/usr/local/bin/whisper-cli \
    WHISPER_RKNN_BACKEND_PATH=/usr/local/lib/libggml-rocket.so \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

ARG JELLYFIN_FFMPEG_DEB=jellyfin-ffmpeg7_7.1.4-3-trixie_arm64.deb
WORKDIR /workspace
RUN apt-get update && \
    apt-get install -y --no-install-recommends aria2 ca-certificates curl libgomp1 && \
    curl -fsSL -o /tmp/jellyfin-ffmpeg7.deb \
      "https://repo.jellyfin.org/files/ffmpeg/debian/latest-7.x/arm64/${JELLYFIN_FFMPEG_DEB}" && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /tmp/jellyfin-ffmpeg7.deb && \
    rm -f /tmp/jellyfin-ffmpeg7.deb && \
    ln -sf /usr/lib/jellyfin-ffmpeg/ffmpeg /usr/local/bin/ffmpeg && \
    ln -sf /usr/lib/jellyfin-ffmpeg/ffprobe /usr/local/bin/ffprobe && \
    rm -rf /var/lib/apt/lists/*

COPY --from=whisper-rknn-build /opt/rknn-whisper/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=whisper-rknn-build /opt/rknn-whisper/lib/ /usr/local/lib/
RUN ldconfig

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
