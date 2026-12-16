# NanoPi M6 版

面向 NanoPi M6（RK3588S，16 GB，Debian 13 ARM64 + Docker Compose）的独立 ARM64 转录与翻译版本。

- **本地识别（默认）**：基于 **RKNN NPU** 运行 Whisper（`whisper.cpp` + `ggml-rocket` + `rknpu-submit`），快速失败，不回退 CPU。
- **视频/图片超分（RKNN NPU）**：基于 `librknnrt.so` 三核并行推理（零 PyTorch），支持 `realesr-general-x4v3`（FP16 推荐）与 `realesr-general-x4v3-int8`（INT8 快速），首次使用时通过 `aria2` 从 Hugging Face 按需下载并校验 SHA256；与 Whisper 共用进程级 NPU 互斥锁（`/workspace/storage/.rknn_npu.lock`）。
- **管理中心**：本地/受信任环境免密直达，无需配置管理密码。
- **云端识别（可选）**：支持 ElevenLabs Scribe v2。
- **字幕翻译（可选）**：使用 OpenAI 兼容接口（默认配置指向 DeepSeek），支持 SRT / WebVTT，启用翻译后输出同时间轴的原文、译文与双语字幕。
- **任务链**：上传一次视频，依次执行 RKNN 超分、转录和可选的字幕翻译。
- **输出打包与低数据传输**：支持全部转录类型（字幕与文本 ZIP、带软字幕视频直出/批量 ZIP、字幕与视频统一 ZIP），并支持浏览器端 `ffmpeg.wasm` 低数据传输模式。
- **外部调用**：支持通过 `POST /api/transcriptions` 提交任务。

## 内置 GGML 模型

管理中心支持一键通过 aria2 下载，并自动执行 NPU 热身校验：

- `large-v3-turbo-q5_0`（默认推荐）
- `large-v3-turbo-q8_0`
- `small-q5_1`
- `medium-q5_0`
- `base-q5_1`

## 在 M6 部署启动

1. 在 M6 创建 `/opt/better-video/`，将 `deploy/compose/docker-compose.transcription-lite.yml` 合并 `deploy/compose/docker-compose.nanopi-m6-rknn.yml` 的设备与库映射后保存为 `compose.yaml`（或启动时用 `-f` 同时指定两个文件）。

   RKNN 透传项包括：`/dev/dri/card1`、`/dev/dri/renderD129`、`/dev/dma_heap/system`、宿主机 `/lib/librknnrt.so`（只读挂载）以及 `render`/`video` 组 GID。

2. 在 `/opt/better-video/` 创建权限为 `0600` 的 `.env`（按需填写云端密钥，管理页免密无需密码）：

   ```dotenv
   ELEVENLABS_API_KEY=
   DEEPSEEK_API_KEY=
   DEEPSEEK_BASE_URL=https://api.deepseek.com
   DEEPSEEK_MODEL=deepseek-flash
   ```

   `DEEPSEEK_BASE_URL` 和 `DEEPSEEK_MODEL` 可省略，默认使用上述值。首次初始化配置时读取这些环境变量。管理中心的「翻译源设置」和「ElevenLabs Scribe」可在线更新或移除密钥，保存后立即生效。翻译源也支持无需密钥的 OpenAI 兼容服务，例如本地 Ollama 或 vLLM。

3. 启动并检查状态（默认绑定 `127.0.0.1:8501`）：

   ```bash
   cd /opt/better-video
   docker compose up -d
   docker compose ps
   ```

4. 在本机通过 SSH 端口转发访问 `http://127.0.0.1:8501`：

   ```bash
   ssh -N -L 8501:127.0.0.1:8501 workbox
   ```

> [!NOTE]
> 任务记录与字幕文件保存在独立 Docker 数据卷中。若将监听地址改为局域网地址，可访问该端口的用户提交的任务会消耗已配置的云端额度。

## 健康检查与 RKNN NPU 自检

管理中心的「测试」可运行 RKNN / RKMPP 硬件自检，也可针对已安装的转录模型运行 5 秒静音音频 NPU 热身。

部署后可直接验证服务与 RKNN NPU 环境：

```bash
curl -i http://127.0.0.1:8501/api/health
curl -i http://127.0.0.1:8501/api/health/rknn
docker compose exec transcription-lite python -m app.src.Services.rknn_probe
```

- 全部通过：CLI 返回 `0`，`/api/health/rknn` 返回 HTTP `200`。
- 任一设备、权限或 `librknnrt.so` 缺失：立即失败（退出码 `1` / HTTP `503`）。

## 构建与自动交付

- **CI 工作流**：`.github/workflows/build-transcription-lite.yml` 在 `nanopi-m6` 分支运行，使用原生 ARM64 Runner（`ubuntu-24.04-arm`）编译 `whisper.cpp` + `ggml-rocket` + `rknpu-submit`（运行阶段包含 `libgomp1`）、执行原生二进制动态库校验（`ldd` 与 `whisper-cli --help` / `ffmpeg` / `ffprobe`）、前后端测试与容器启动校验，通过后推送 `kindmitaishere/mitahill-better-video-transcription-lite`（`sha-<提交 SHA>` 与 `latest`）。
- **本地镜像与容器命名**：部署脚本在 M6 本地统一将运行镜像打标为 `better-video:latest`，容器名固定为 `better-video`；健康检查通过后自动清理远程拉取标签、临时回滚标签及旧镜像，确保 M6 仅保留一个 `better-video:latest` 镜像。
- **一键交付**：

  ```bash
  bash scripts/loop/m6-loop.sh ship "提交信息"
  ```

  自动完成提交、推送 `nanopi-m6`、等待 CI 通过、在 M6 无活动任务时通过 `ssh workbox` 拉取 `sha-<提交 SHA>` 镜像并切换为 `better-video:latest`（容器 `better-video`）、执行健康检查并清理旧镜像（失败自动回滚）。

  常用子命令：`check`（检查环境与 SSH）、`sync`（拉取分支）、`deploy`（仅重部署镜像）。
