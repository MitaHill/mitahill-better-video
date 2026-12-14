# NanoPi M6 版

这是面向 NanoPi M6 的独立 ARM64 分支版本，运行底座为 16 GB 的 NanoPi M6（RK3588S）、Debian 13 ARM64 和 Docker Compose。BetterVideo 接收音频或视频，用 FFmpeg 从视频提取音频，默认使用基于 **RKNN NPU** 的本地 Whisper（`whisper.cpp` + `ggml-rocket` + `rknpu-submit`，快速失败，严禁回退 CPU），也支持可选切换到云端 ElevenLabs Scribe v2。选择翻译时，字幕文本发往 DeepSeek 的 OpenAI 兼容接口。支持 SRT 和 WebVTT。启用翻译后，结果包含使用同一时间轴的原文、译文和双语字幕。

内置 5 个面向 RK3588 的 GGML 量化模型（可在管理中心一键通过 aria2 下载并自动完成 NPU 热身校验）：
- `large-v3-turbo-q5_0`（默认推荐）
- `large-v3-turbo-q8_0`
- `small-q5_1`
- `medium-q5_0`
- `base-q5_1`

## 构建与发布

`build-transcription-lite.yml` 在 `nanopi-m6` 分支上运行。GitHub Actions 使用原生 ARM64 Runner 编译 `whisper.cpp` + `ggml-rocket` + `rknpu-submit`、运行全部测试并启动 Compose 验证。通过后发布到 Docker Hub 的 `kindmitaishere/mitahill-better-video-transcription-lite`。

使用 `scripts/loop/m6-loop.sh ship "提交信息"` 可一键完成提交、推送 `nanopi-m6`、等待 GitHub Actions 构建与测试通过，再通过 `ssh workbox` 自动拉取对应 `sha-<提交 SHA>` 镜像更新 M6 容器、健康检查并自动清理不再使用的旧镜像（如需回滚直接使用 Git）。

## 在 M6 启动

1. 将 `deploy/compose/docker-compose.transcription-lite.yml` 放到 M6 的 `/opt/better-video/compose.yaml`。
2. 在同目录创建权限为 `0600` 的 `.env`，填入本机配置。

   ```dotenv
   ADMIN_INITIAL_PASSWORD=
   ELEVENLABS_API_KEY=
   DEEPSEEK_API_KEY=
   DEEPSEEK_BASE_URL=https://api.deepseek.com
   DEEPSEEK_MODEL=deepseek-flash
   ```

   DeepSeek 地址和模型可以省略，默认使用上面的值。两个 API 密钥由容器运行时读取，变更后重新运行 `docker compose up -d`。

3. 在 M6 的 `/opt/better-video` 执行 `docker compose up -d`，然后用 `docker compose ps` 查看状态。Compose 会从 Docker Hub 拉取镜像。本机端口默认是 `127.0.0.1:8501`。
4. 在 Mac 用 `ssh -N -L 8501:127.0.0.1:8501 workbox` 转发，再打开 [BetterVideo](http://127.0.0.1:8501)。
5. 上传带语音的音频或视频，选择 SRT 或 VTT。需要译文时选择目标语言。任务完成后下载字幕并检查时间码。外部流程也可通过 `POST /api/transcriptions` 提交任务。

## RKNN NPU 透传与最小自检

NanoPi M6 的本地 Whisper 仅基于 RKNN NPU 运行（快速失败，不回退 CPU）。在 M6 宿主机部署时，需合并 `deploy/compose/docker-compose.nanopi-m6-rknn.yml` 的设备与动态库映射（透传 `/dev/dri/renderD129`、`/dev/dma_heap/system`、宿主机 `/lib/librknnrt.so` 及 `render`/`video` 组 GID）。

部署后可用内置最小测试程序验证容器内 RKNN 配置是否就绪：

```bash
docker compose exec transcription-lite python -m app.src.Services.rknn_probe
curl -i http://127.0.0.1:8501/api/health/rknn
```

全部检查通过时 CLI 返回 `0`、接口返回 HTTP `200`；任一设备、权限或 `librknnrt.so` 缺失时立即失败（退出码 `1` / HTTP `503`）。

任务记录和字幕文件保存在独立的 Docker 数据卷。提交入口沿用 BetterVideo 工作台的访问方式。若把监听地址从回环改成局域网地址，由能访问该端口的人提交的任务会使用已配置的云端额度。
