# 任务链

工作台的「任务链」页签位于 `/chain`。在 Vue Flow 画布上选择一份输入媒体，然后连接超分增强、转录翻译或格式转换节点。预设「并行分支：超分 + 原片转录」让两个根节点直接使用原片。转录也可接在超分之后，使用超分结果。

## 画布与 API

画布支持添加多个「输入媒体」与「输出产物」节点（至少各保留一个）。单输入时向 `POST /api/chains` 提交 `file` 与 JSON 编码的 `graph`（输入 ID 写为 `input`）；多输入时以 `files` + `file_node_ids` 配对上传，并在 `graph.inputs` 中声明各输入节点 ID。处理节点最多八个。除「人工确认（`gate`）」与「输出产物（`output`）」外，每个处理节点只有一路输入，可以把产物交给多个后继节点。图必须无环，并且每个处理节点都要能从输入媒体到达。转录节点和会产生多个文件的转换节点只能作为分支末步（可通过 `error` 失败兜底端口外接备选处理节点）。NanoPi M6 版仅支持增强和转录，每个转录节点都要通过模型、引擎和翻译提供器校验。

画布上的每个「输出产物」节点独立汇总并下载对应连线上游的产物。画布导入和导出的 JSON 保留节点位置、多输入元数据（`inputMetas`）和展示用连线。

原有客户端可继续提交 `steps`，上限为五步，响应保持 `chain_id` 和 `task_ids`。使用 `graph` 时额外返回 `node_task_map`。请求和响应示例见 [API 文档](API.md#post-apichains)。

## 存储与调度

- 每条任务链是一个 `batch_category = "chain"` 的批次。每个处理节点是一条普通的 `task_queue` 记录，通过 `task_batch_items` 归入批次。`chain_step` 记录拓扑顺序。
- DAG 的处理节点依赖存入 `task_chain_edges`。线性 `steps` 链保留 `chain_next_task_id`，Worker 和管理接口在没有边记录时读取该字段。
- 服务端先校验图和表单参数，再上传文件和分配任务目录。多个根任务通过硬链接共享原片内容，各自拥有独立的上传路径。批次、任务、批次成员和边统一在一个 SQLite 事务中提交，失败会回滚并清理已创建的任务目录。
- 直连输入的根节点为 `PENDING`，其他节点为 `WAITING`。Worker 只领取 `PENDING`，按原有队列顺序逐个运行任务。
- 父任务完成后，Worker 逐一检查等待中的子节点，校验产物存在且是该管线可用的单个媒体文件。输入路径、媒体信息和 `PENDING` 状态一次写入。同一个父产物可以供多个子节点使用。
- 某分支失败时，Worker 将可达的等待节点标为 `FAILED`。兄弟分支继续运行。启动时 `recover_chains()` 会补做尚未完成的推进或失败传播，重复调用不会修改已释放的节点。

## 状态、结果与取消

| 操作 | 入口 |
| --- | --- |
| 查询画布状态与可重试动作 | `GET /api/chains/<chain_id>/canvas` |
| 原地重试失败工作流 | `POST /api/chains/<chain_id>/retry`（`retry_failed` / `rerun`） |
| 下载指定输出节点产物 | `GET /api/chains/<chain_id>/outputs/<node_id>/result` |
| 查询状态与子任务 | `GET /api/batches/<chain_id>` |
| 订阅进度 | Socket.IO `join`，传入 `chain_id` |
| 下载整个批次 | `GET /api/batches/<chain_id>/result`，要求批次全部完成 |
| 下载成功分支的单项结果 | `GET /api/tasks/<task_id>/result` |
| 管理员取消批次 | `POST /api/admin/batches/<chain_id>/cancel` |

当工作流存在失败节点且已无活跃子任务（`PENDING`/`PROCESSING`/`PAUSED`）时，画布右上角按钮按服务端返回的 `run_actions` 自动切换为 **「从失败处重试」**（复用已完成上游产物、仅原地重置失败及受影响下游）与下拉 **「从头重跑」**。重试通过 `_workflow_attempt` 隔离产物目录，并校验运行代际与任务状态，避免旧进程或旧事件覆盖新重试。

管理员取消单个活动任务时，所有可达的 `WAITING` 和 `PENDING` 后继会一起取消。取消整个批次时，各个根和其余活动任务都会被取消。

下游直接读取上游结果路径。管理端删除上游任务会连带删除它的结果文件。在依赖该结果的任务结束前应保留上游任务。
