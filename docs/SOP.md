# 运行与开发 SOP

## 运行规则

- 标准运行目录是 `pre-run/`。
- 持久化数据必须放在 `pre-run/storage/`。
- 不用项目根目录下的临时 `docker run` 验证正式部署，避免挂载或生成错误的存储路径。
- 服务端口是 `8501`。重启前先确认端口没有冲突。
- Compose 项目名固定为 `mitahill-better-video`，容器名保留 `better_video`。
- 标准运行容器时区使用 GMT+8（`TZ=Asia/Shanghai`）。

## 工程原则

本项目优先级固定为：

> 易实现、稳健、最小改动、简单。

- 优先复用已有 API、服务、数据库工具和 Worker 模块。
- 不为未来可能性提前增加抽象、状态机、调度器或多套路径。
- 启动、恢复、清理、模型加载必须短链路、可解释、失败清晰。
- 一个方案如果更聪明但更难维护，默认不采用。
- 前端只保留后端真实生效、用户确实需要的配置项。

## 进程模型

- `app/main.py` 是正常运行时唯一进程管理入口。
- 主进程做的第一件事是打印启动横幅（`app/src/Utils/banner.py`），在初始化日志之前，所以横幅出现在所有日志行上方。横幅直接写 stdout 不走 logging：logging 会给每行加上时间戳和级别前缀把字元画打散，也会往日志库里塞几十行。Worker 和任务进程是独立进程，不打印横幅。
- Flask 提供 API 和静态前端。
- Worker 由主进程管理为独立子进程。
- Worker 只负责排队和监督。每个任务在独立子进程中运行。
- 任务完成、失败、取消或服务停止时，Worker 结束对应任务进程组。
- 不在常驻 Worker 中缓存 GPU 模型，也不维护跨任务显存回收逻辑。
- 前端不能启动 Worker。
- 收到 SIGTERM / SIGINT 时，主进程必须干净结束 Worker。

## 初始化规则

避免在模块 import 阶段做重活。

GPU 探测、模型必要文件检查、`nvidia-smi`、模型加载等操作必须放在明确的运行初始化流程里，不写在顶层 import 中。

## 启动自检

- 启动自检默认开启，并保持最小。
- 第一件事是执行 `nvidia-smi`。失败时输出命令结果并终止进程。
- 自检可以通过已有服务/Worker 跑一个很小的 GPU 任务。
- 自检结束后必须删除任务记录和临时文件。
- 自检不能下载模型，也不能做大范围模块验证。
- 更深的验证放到管理页测试工具或人工 smoke test。

## 性能与清理

- 生产日志默认 `INFO`，避免帧级、tile 级调试日志；管理面板保存 INFO+ 日志与 Python warnings。
- 系统日志文件和数据库日志固定保留 14 天，启动时清理过期记录。
- 每个重模型任务独占一个任务进程。显存不足时清晰失败，不重试、不降级。
- 任务进程结束即释放 CUDA 上下文。不要增加跨任务模型注册、空闲显存轮询或 `empty_cache` 兜底。
- 视频增强首次预览生成后立即发送带预览帧号的实时事件，前端据此刷新原始与增强预览。
- 转录视频默认使用软字幕流，复制原视频和音频流。
- 翻译任务输出原文、译文、双语三种字幕；不翻译时只输出原文字幕。
- 翻译按原字幕索引分批，默认每批最多 20 条且原文最多 6000 UTF-8 字节（超限单条独立处理），4 批并发。`TRANSCRIPTION_TRANSLATOR_BATCH_SIZE` 可设为 1–50，`TRANSCRIPTION_TRANSLATOR_CONCURRENCY` 可设为 1–16；配置来自运行环境，不新增管理页字段。
- 批次只携带前后各 3 条原文作为上下文，每条上下文最多 1000 UTF-8 字节，不依赖前批译文。批量 JSON 协议优先于自定义提示词的输出格式要求；程序校验完整且唯一的字幕 ID，按 ID 回填译文，保留原始顺序和时间戳。DeepSeek Flash 显式关闭思考，其它模型不附加专属参数。
- 批量请求连接超时 10 秒、读取超时 90 秒，输出上限 8192 token。连接错误（含响应正文传输中断）、超时、429 和 5xx 最多重试两次，退避 1/2 秒，优先遵守 `Retry-After`（最多 30 秒）；401/403/404 明确失败。批量格式错误或截断只拆当前批为单条补译；耗尽请求重试时只回退当前批，单条失败沿用已配置的 fallback。批量原始响应不能作为单条译文，一次超时不会让全文停止翻译。
- 翻译进度按已处理字幕数累计，每秒最多上报一次，结束强制刷新；翻译阶段不启动 `nvidia-smi`。日志记录批次数、并发数、耗时、请求数、重试数、回退数和 API token usage，不记录字幕正文、密钥或响应正文。
- 双语字幕用真实换行分行，译文在上、原文在下；字幕折行按 `max_line_chars` 逐行计算，两行互不影响，不把整段压成一行。
- 字幕封装使用 `/workspace/storage/tmp/subtitles/` 下的安全临时文件，ffmpeg 结束后立即删除。
- 视频增强合帧前逐个核对抽出来的每一帧都有对应输出，缺帧明确失败，不只比总数（`frames_out` 里的残留文件会把空洞补平）。断点续跑只信任连续的前缀，从第一个缺号处重新开始，不把历史空洞一路带到合帧。
- FFmpeg 编码器探测结果在进程内缓存，避免任务提交和合帧路径上反复 fork `ffmpeg -encoders`。编码器清单和单个编码器的试编码都只缓存成功结果：异常、空清单、试编码失败都不写缓存，下次重新探测。NVENC 会话占满、驱动抖动这类瞬时失败因此不会把整个进程永久卡在“无可用编码器”。
- 基础镜像固定使用 FFmpeg 8.1 GPL 静态构建，不使用持续变化的 master 构建，并校验下载文件 SHA256。
- 转录本地识别：标准版支持 Faster-Whisper 标准模型（`tiny`、`base`、`small`、`medium` 的多语言与 `.en` 版本，以及 `large-v1`、`large-v2`、`large-v3`，CUDA 必需）；NanoPi M6 版（`BETTERVIDEO_TRANSCRIPTION_LITE=1`）使用 RKNN NPU Whisper（`whisper.cpp` + `ggml-rocket`，内置 5 个 GGML 量化模型，默认 `large-v3-turbo-q5_0`）。两者均不增加 CPU fallback。
- ElevenLabs Scribe v2 属于实验性云端转录。密钥由管理页面保存，单个文件按 3GB 上限校验，失败时不自动重试或回退到本地模型。
- 云端转录只在上传阶段报告字节进度；上传完成后显示云端处理中，不伪造服务端推理百分比。
- 取消云端任务会终止本地请求进程，但远端任务可能已经开始并产生费用。
- 转录任务中断后从语音识别开始重新执行，不复用旧字幕或译文。
- 模型从 Hugging Face 下载 CTranslate2 文件，不在本地转换；检查 `model.bin`、`config.json`、`tokenizer.json` 和模型对应的词表文件，随后用短音频热身。`preprocessor_config.json` 不参与检查。
- 显存不足时清晰失败，不尝试降级到 CPU 或其它精度。
- 字幕与文本转录可以启用低数据传输：前端用同源托管的 ffmpeg.wasm 提取 m4a 音频后再提交，后端仍走普通转录任务路径。
- 上传文件不设应用大小上限，实际可上传大小取决于浏览器、反向代理和持久化磁盘剩余空间。
- 自动过期删除任务当前禁用。任务文件和数据库记录由管理员在任务总览里显式删除；批量任务按批次 ID 折叠显示，展开后可查看子任务归属；批次状态页通过 WebSocket 接收聚合状态。

## 构建与部署

GitHub Actions 在以下情况自动触发一次构建：

- 推送（含提交）到 `dev` 或 `main`，或推送 `v*` 标签
- 针对 `dev` 或 `main` 的 PR 开启（`opened`）或关闭（`closed`）；PR 已合并时由随后的 push 触发，不重复构建
- PR 事件只构建并运行单元测试，不登录也不推送 Docker Hub

构建并通过单元测试后发布到 Docker Hub：

- `dev` 发布为 `kindmitaishere/mitahill-better-video:dev`，不清空仓库，不动 `latest`
- `main` 发布为 `kindmitaishere/mitahill-better-video:latest`，推送前先清空该仓库的全部旧标签
- `v*` 标签使用原版本号作为镜像标签，同时打 `latest`，推送前同样先清空旧标签
- 仓库 Actions Secrets 必须配置 `DOCKERHUB_USERNAME` 和 `DOCKERHUB_TOKEN`，Token 需要 Read, Write, Delete 权限
- 完整规则、注意事项和故障处理见 `docs/CI_CD.md`

推送 `v*` 标签且镜像构建成功后，会自动创建或更新 GitHub 发行版：

- 以 `alpha`、`beta` 结尾的标签一律标记为预览版（预发行版），标题追加“预览版”
- 发行版说明包含 Docker 拉取和运行命令，内容原样摘自 `README.md` 中 `release-docker:start` 与 `release-docker:end` 标记之间的段落（统一使用 `latest` 标签）；修改命令时只需改 README

快速启动脚本是 `scripts/quick-start.sh`，用于检测环境并拉取项目。检测通过后，会自动运行 `quick-deploy`。

```bash
curl -fsSL https://raw.githubusercontent.com/MitaHill/mitahill-better-video/main/scripts/quick-start.sh | bash
```

部署脚本是 `scripts/quick-deploy.sh`，必须在项目仓库内运行，只负责构建镜像和启动容器。

```bash
bash scripts/quick-deploy.sh
```

`quick-deploy` 会检查 Debian 系统、NVIDIA GPU、Docker、DockerHub、GitHub、Docker GPU 调用能力，再执行标准构建和 `pre-run` 启动流程。
脚本会根据系统时区显示中文或英文，并自动区分 WSL2 与标准 Linux。

只检查环境：

```bash
bash scripts/quick-deploy.sh --check-only
```

允许脚本安装缺失依赖：

```bash
curl -fsSL https://raw.githubusercontent.com/MitaHill/mitahill-better-video/main/scripts/quick-start.sh | bash -s -- --install-deps
```

如果 NVIDIA GPU 和互联网正常，但 Docker 或 NVIDIA Container Toolkit 缺失，脚本会询问是否允许自动安装。

脚本模块放在 `scripts/quick-deploy-src/`。WSL2 会自动附加 `docker-compose.wsl2.yaml`，不直接修改 `pre-run/docker-compose.yaml`。

`pre-run/.env` 被 git 忽略，全新克隆后不存在，应用也不依赖它。若直接 `docker compose up`，Docker 会把缺失的 `.env` 建成目录。`quick-deploy` 启动前会自动处理：`.env` 是目录则删除，不存在则创建空文件。手动从 `pre-run/` 部署时，先 `touch .env`。

从仓库根目录构建应用镜像：

```bash
docker compose -f deploy/compose/docker-compose.build.yml build app_image
```

从 `pre-run/` 部署：

```bash
cd pre-run
docker compose up -d --force-recreate
docker compose ps
docker compose logs --tail=200 better_video
```

模型打包规则：

- 小型、稳定、重复使用的模型可以随项目或镜像持久化。
- 大型模型权重放基础镜像层或显式模型卷，不提交进源码仓库。
- 默认镜像不包含 VoiceFixer、DeepFilterNet 等音频增强模型。
- FFmpeg 默认使用 Ubuntu 软件源版本，优先兼容旧 NVIDIA 驱动。
- 前端只展示当前容器和 GPU 实测可用的编码器。

## 验证清单

1. 容器运行且没有反复重启。
2. `/api/health` 返回正常。
3. 日志没有启动 traceback。
4. 前端可以通过 `8501` 打开。
5. 小任务可以提交、完成，并能在管理页删除。

常用检查：

```bash
python3 -m compileall -q app/src
cd app/WebUI && npm run build
cd ../../pre-run && docker compose config
```

行为改动需要额外跑一个小任务，确认状态、输出和日志。

## Git 工作流

- `dev`：标准版开发分支，新功能、修复、文档改动从这里开始。
- `main`：标准版稳定分支，只放已测试、可发布版本。
- `nanopi-m6`：NanoPi M6 ARM64 分支，交付使用 `scripts/loop/m6-loop.sh ship`，详见 `docs/NANOPI_M6.md`。
- 不直接在 `main` 开发。
- 合入 `main` 前必须先同步远程 `main`，避免覆盖别人提交。
- 不用强制推送把 `dev` 压到 `main`。
- 如果远程 `main` 有新提交，只把本次需要发布的提交合入 `main`。
- 每次测试交付必须执行 `scripts/loop/dev-loop.sh ship`，以对应提交的 CI 全量测试、部署和健康检查为依据，再由用户手动验收；本地测试仅用于开发排查，不能单独作为交付依据。详见 `docs/CI_CD.md`。
- 每次代码行为变化后，同步更新相关项目文档；没有文档影响时，在提交前确认无需更新。

提交信息保持短而清楚，可以使用：

- `feat:` 功能或行为变化
- `fix:` 问题修复
- `docs:` 文档
- `perf:` 性能
- `chore:` 维护

推送前检查：

```bash
git status -sb
git log --oneline --decorate -5
```

推送当前分支：

```bash
git push -u origin "$(git branch --show-current)"
```

## 版本规则

- 版本号写在 `VERSION`。
- 带 `alpha` 或 `beta` 后缀的版本都是预览版。
- 没有后缀的纯版本号才是正式发行版。
- Git 标签使用 `v` 前缀，例如 `v0.0.2-alpha`、`v0.1.0`。
- `alpha` / `beta` 标签创建 GitHub Release 时必须勾选预览版。
- 纯版本号标签创建 GitHub Release 时作为正式发行版。

示例：

| 版本号 | 标签 | Release 类型 |
| --- | --- | --- |
| `0.0.2-alpha` | `v0.0.2-alpha` | 预览版 |
| `0.1.0-beta` | `v0.1.0-beta` | 预览版 |
| `0.1.0` | `v0.1.0` | 正式发行版 |
