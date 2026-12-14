# 项目文档

这里存放运行、开发和排障需要长期保留的文档。`README.md` 只保留快速入口，具体规则以本目录为准。

## 文档索引

- [NanoPi M6 版](NANOPI_M6.md)：ARM64 + RKNN NPU 部署、模型、自检与交付循环。
- [运行与开发 SOP](SOP.md)：日常运行、构建、验证、Git 和版本规则。
- [CI/CD 与发布说明](CI_CD.md)：GitHub Actions 构建、镜像标签、清理策略与交付脚本。
- [架构说明](ARCHITECTURE.md)：进程模型、模块边界、存储路径和关键约束。
- [API 说明](API.md)：任务、转录、健康检查与管理接口。
- [任务链设计](TASK_CHAIN.md)：多步串联的数据模型与推进规则（前端入口暂时隐藏）。
- [WSL2 部署提示](WSL2.md)：WSL2 下 NVIDIA / Docker 常见问题。
- [真实 IP 部署](DEPLOY_REAL_IP.md)：Nginx、FRP、Proxy Protocol 配置。
- [第三方代码与模型](THIRD_PARTY.md)：外部代码、模型来源和许可证。
- [Compose 工作流](../deploy/compose/README.md)：构建、开发、测试 Compose 文件。

## 分支与运行入口

- **标准版（NVIDIA GPU）**：分支 `dev` / `main`，标准运行目录 `pre-run/`，持久化数据在 `pre-run/storage/`（`upload/`、`output/`、`data/tasks.db`、`logs/`、`models/`）。
- **NanoPi M6 版（ARM64 / RKNN NPU）**：分支 `nanopi-m6`，使用 `deploy/compose/docker-compose.transcription-lite.yml` + `deploy/compose/docker-compose.nanopi-m6-rknn.yml`，数据保存在独立 Docker 数据卷。

## 项目原则

代码和文档遵循同一条原则：

> 易实现、稳健、最小改动、简单。

不为假想需求增加复杂抽象；前端只暴露真实生效的配置项；后端失败清晰报错，不做静默降级；代码行为变更后同步更新相关文档。
