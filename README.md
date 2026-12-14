# MitaHill Better Video - 自部署视频增强与转录平台

![Docker](https://img.shields.io/badge/docker-ready-brightgreen.svg)
![GPU](https://img.shields.io/badge/NVIDIA-GPU-green.svg)
![NPU](https://img.shields.io/badge/RK3588-RKNN%20NPU-blue.svg)
![Python](https://img.shields.io/badge/python-3.10-blue.svg)
![Flask](https://img.shields.io/badge/Flask-2.3-black.svg)
![Vue](https://img.shields.io/badge/Vue-3-42b883.svg)

容器化自部署的视频/图片超分辨率增强与音视频转录翻译平台，支持批量处理和 HTTP API 接入。

- **标准版（NVIDIA GPU）**：视频/图片超分增强（Real-ESRGAN / HAT）+ 本地 Whisper 转录（Faster-Whisper CUDA）+ ElevenLabs Scribe v2 + OpenAI 兼容翻译。
- **NanoPi M6 版（ARM64 / RK3588S NPU）**：专注音视频转录与翻译，默认使用 **RKNN NPU** 本地 Whisper（`whisper.cpp` + `ggml-rocket`），可选 ElevenLabs Scribe v2 和 DeepSeek 翻译。详见 [NanoPi M6 文档](docs/NANOPI_M6.md)。

## 快速部署（标准版 / NVIDIA GPU）

新机器一键初始化并部署：

```bash
curl -fsSL https://raw.githubusercontent.com/MitaHill/mitahill-better-video/main/scripts/quick-start.sh | bash
```

已有仓库时直接部署或仅检查环境：

```bash
bash scripts/quick-deploy.sh
bash scripts/quick-deploy.sh --check-only
```

需要脚本自动安装缺失的 Docker 或 NVIDIA Container Toolkit：

```bash
curl -fsSL https://raw.githubusercontent.com/MitaHill/mitahill-better-video/main/scripts/quick-start.sh | bash -s -- --install-deps
```

WSL2 部署请先看 [WSL2 部署提示](docs/WSL2.md)。

### 使用 Docker Hub 镜像（免构建）

<!-- release-docker:start -->
拉取镜像：

```bash
docker pull kindmitaishere/mitahill-better-video:latest
```

运行容器（需要 NVIDIA Driver 与 NVIDIA Container Toolkit，先在当前目录准备好 `.env` 配置文件）：

```bash
mkdir -p storage
docker run -d \
  --name better_video \
  --gpus all \
  --network host \
  --restart unless-stopped \
  -e NVIDIA_VISIBLE_DEVICES=all \
  -e NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
  -e TZ=Asia/Shanghai \
  -v "$PWD/storage:/workspace/storage" \
  -v "$PWD/.env:/workspace/config/.env" \
  kindmitaishere/mitahill-better-video:latest
```

启动后访问 `http://127.0.0.1:8501`。
<!-- release-docker:end -->

### 手动构建并启动

```bash
git clone https://github.com/MitaHill/mitahill-better-video.git
cd mitahill-better-video
docker compose -f deploy/compose/docker-compose.build.yml build base_image
docker compose -f deploy/compose/docker-compose.build.yml build app_image
cd pre-run && touch .env && docker compose up -d
```

服务默认监听 `8501` 端口，访问 `http://<服务器地址>:8501`。

## 核心功能

### 1. 增强任务（标准版）

- 图片 / 视频超分辨率增强，支持批量提交与长视频分段处理
- 动态检测当前 GPU 可用硬件编码器（H.264 / H.265 / AV1）
- 内置模型：
  - `realesrgan-x4plus`：通用高清（默认）
  - `realesr-general-x4v3`：通用快速，支持降噪强度调节
  - `realesr-animevideov3`：二次元视频，速度最快
  - `realesrgan-x4plus-anime`：二次元静图
  - `real-hat-gan-x4`：真实图像最高画质（固定 fp32，速度最慢）

### 2. 转录与翻译

- **本地识别**：标准版使用 Faster-Whisper（CUDA）；NanoPi M6 版使用 RKNN NPU Whisper（`whisper.cpp` + `ggml-rocket`）。显存或 NPU 不可用时直接失败，不回退 CPU。
- **云端识别**：支持 ElevenLabs Scribe v2（实验性，密钥保存在服务端管理配置中）。
- **字幕翻译**：支持 OpenAI 兼容 `/v1/chat/completions` 接口（OpenAI、DeepSeek、vLLM、Ollama 等）。
- **输出格式**：SRT / WebVTT 字幕包，或带软字幕的视频（启用翻译时嵌入原文、译文、双语三条软字幕轨）。

### 3. 后端管理

- 任务状态总览、取消与删除（支持批次折叠）
- GPU 使用率监控与系统日志查看
- 转录模型下载（aria2 断点续传）与模型/翻译源连通测试
- 管理员密码、维护模式与受信代理（真实 IP）配置

## 系统要求

### 标准版（NVIDIA GPU）

- **硬件**：8GB+ 内存（推荐 16GB+）、支持 CUDA 的 NVIDIA GPU（4GB 显存可跑 `small` 模型与基础增强，推荐 8GB+）、32GB+ 可用磁盘
- **软件**：Docker、NVIDIA Driver、NVIDIA Container Toolkit，宿主机可执行 `nvidia-smi`

验证 Docker GPU 环境：

```bash
docker run --rm --gpus all nvidia/cuda:12.1.1-cudnn8-runtime-ubuntu22.04 nvidia-smi
```

### NanoPi M6 版（ARM64）

- NanoPi M6（RK3588S）+ Debian 13 ARM64 + Docker Compose + RKNN NPU 驱动与 `/lib/librknnrt.so`
- 部署与自检见 [NanoPi M6 文档](docs/NANOPI_M6.md)

## 运行目录与常用命令

标准版运行入口为 `pre-run/`，持久化数据保存在 `pre-run/storage/`（`upload/`、`output/`、`data/`、`logs/`、`models/`）。

```bash
cd pre-run
docker compose ps                                # 查看状态
docker compose logs -f better_video              # 查看日志
docker compose up -d --force-recreate            # 重启服务
```

## 故障排除

- **容器内无法使用 GPU**：先确认宿主机 `nvidia-smi` 和上面的 Docker GPU 验证命令正常，驱动异常不要先改代码。
- **没有可用 GPU 编码器**：程序按 FFmpeg 与当前驱动实测可用编码器；旧显卡通常仅支持 `h264`/`h265`，AV1 需要较新显卡。
- **Whisper 显存不足（OOM）**：任务会明确失败，不回退 CPU；在管理页下载并切换较小模型即可。
- **模型下载慢**：模型从 Hugging Face 下载，建议宿主机具备稳定国际网络，或手动放入 `pre-run/storage/models/transcription/whisper/`。

## 项目结构

```text
mitahill-better-video/
├── app/               # Flask 后端、Worker 流水线与 Vue 前端
├── deploy/            # Dockerfile 与 Compose 配置
├── docs/              # 文档目录
├── pre-run/           # 标准版运行入口
└── scripts/           # 部署脚本、交付循环脚本与测试
```

## 开发与交付

- **代码原则**：易实现、稳健、最小改动、简单。不静默降级，任务结束立即释放硬件资源。
- **分支约定**：
  - `main`：稳定分支，发布标准版 `latest`
  - `dev`：日常开发分支，交付使用 `bash scripts/loop/dev-loop.sh ship "提交说明"`
  - `nanopi-m6`：NanoPi M6 ARM64 分支，交付使用 `bash scripts/loop/m6-loop.sh ship "提交说明"`
- **版本约定**：带 `alpha`/`beta` 后缀为预览版，纯版本号为正式版。

## 文档索引

- [项目文档索引](docs/README.md)
- [NanoPi M6 部署与自检](docs/NANOPI_M6.md)
- [API 说明](docs/API.md)
- [架构说明](docs/ARCHITECTURE.md)
- [运行与开发 SOP](docs/SOP.md)
- [CI/CD 与发布说明](docs/CI_CD.md)
- [真实 IP 部署](docs/DEPLOY_REAL_IP.md)
- [WSL2 部署提示](docs/WSL2.md)
- [Compose 工作流](deploy/compose/README.md)
