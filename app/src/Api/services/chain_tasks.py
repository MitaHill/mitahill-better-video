"""将线性步骤或工作流图原子写入同一个任务批次。"""

import json
import shutil
from collections import deque
from pathlib import Path

from app.src.Config import settings as config
from app.src.Database import core as db, workflows
from app.src.Utils.chain_conditions import CONDITION_FIELDS, CONDITION_OPERATORS
from app.src.Utils.media_items import CONTROL_CATEGORIES, apply_media_input

from ..routes.transcriptions_handlers.params import (
    apply_transcription_form_params,
    validate_transcription_backend_guard,
    validate_translation_provider_guard,
)
from ..task_parsers import (
    parse_conversion_task_params,
    parse_enhance_task_params,
    parse_transcription_task_params,
)
from .uploads import cleanup_task_dirs, new_task_dirs, save_uploaded_files

CHAIN_MAX_STEPS = 5
DAG_MAX_NODES = 8

_PARSERS = {
    "enhance": parse_enhance_task_params,
    "convert": parse_conversion_task_params,
    "transcribe": parse_transcription_task_params,
}

_ALLOWED_ENHANCE_CODECS = {"h264", "hevc", "h265", "mpeg2video"}


def _parse_max_retries(node):
    value = node.get("max_retries", 0)
    if type(value) is not int:
        raise ValueError("max_retries 必须是整数")
    return min(3, max(0, value))


def _validate_control_params(category, params):
    if category == "condition":
        if params.keys() != {"field", "operator", "value"}:
            return "条件节点的 params 必须包含 field、operator 和 value"
        field, operator = params["field"], params["operator"]
        if not isinstance(field, str) or field not in CONDITION_FIELDS:
            return "条件节点的 field 不支持"
        if not isinstance(operator, str) or operator not in CONDITION_OPERATORS:
            return "条件节点的 operator 不支持"
    if category == "gate" and (params.keys() - {"note"} or not isinstance(params.get("note", ""), str)):
        return "门控节点的 params 只接受字符串 note"
    return None


def _as_form(params):
    """参数解析器是按表单写的，取到的值都是字符串。

    链的步骤参数走 JSON 传进来，复合值会是数组或对象（例如水印时间轴），直接
    交给解析器会在 `json.loads` 上炸掉，所以先还原成表单里的字符串形态。
    """
    form = {}
    for key, value in (params or {}).items():
        if isinstance(value, bool) or value is None:
            form[key] = value
        elif isinstance(value, (dict, list)):
            form[key] = json.dumps(value, ensure_ascii=False)
        else:
            form[key] = value
    return form


def _validate_steps(steps):
    if not isinstance(steps, list) or not steps:
        return "steps 不能为空"
    if len(steps) > CHAIN_MAX_STEPS:
        return f"一条链最多 {CHAIN_MAX_STEPS} 步"

    last_index = len(steps) - 1
    for index, step in enumerate(steps):
        position = index + 1
        if not isinstance(step, dict):
            return f"第 {position} 步格式不正确"
        category = str(step.get("category") or "").strip().lower()
        if category not in _PARSERS:
            return f"第 {position} 步的类别 {category or '(空)'} 不支持"
        if config.TRANSCRIPTION_LITE and category == "convert":
            return f"第 {position} 步不支持转换：NanoPi M6 版只支持转录与视频超分增强任务"
        params = step.get("params")
        if params is not None and not isinstance(params, dict):
            return f"第 {position} 步的 params 必须是对象"
        if index == last_index:
            continue
        # 中间步骤的产物要能直接喂给下一步，所以只允许单输入单输出的形态
        if category == "transcribe":
            return "转录产出的是字幕，只能放在链的最后一步"
        if category == "convert":
            mode = str((params or {}).get("convert_mode") or "transcode").strip().lower()
            if mode != "transcode":
                return f"第 {position} 步的转换模式 {mode} 会产出多个文件，只能放在最后一步"
    return None


def _order_dag(graph):
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, list) or not nodes:
        return None, None, None, "graph.nodes 必须是非空数组"
    if len(nodes) > DAG_MAX_NODES:
        return None, None, None, f"工作流最多 {DAG_MAX_NODES} 个处理节点"

    raw_inputs = graph.get("inputs")
    if raw_inputs is None:
        input_ids = ["input"]
    else:
        if not isinstance(raw_inputs, list) or not raw_inputs:
            return None, None, None, "graph.inputs 必须是非空数组"
        input_ids = []
        for item in raw_inputs:
            if not isinstance(item, str) or not item.strip() or item in input_ids:
                return None, None, None, "输入节点 ID 必须是非空且唯一的字符串"
            input_ids.append(item)
    input_id_set = set(input_ids)

    nodes_by_id = {}
    categories = {}
    for node in nodes:
        node_id = node.get("id") if isinstance(node, dict) else None
        if not isinstance(node_id, str) or not node_id.strip() or node_id in input_id_set or node_id == "input":
            return None, None, None, "处理节点必须有非空的字符串 ID，且不能与输入节点 ID 冲突"
        if node_id in nodes_by_id:
            return None, None, None, f"节点 ID 重复：{node_id}"
        category = str(node.get("category") or "").strip().lower()
        if category not in _PARSERS and category not in CONTROL_CATEGORIES:
            return None, None, None, f"节点 {node_id} 的类别 {category or '(空)'} 不支持"
        if config.TRANSCRIPTION_LITE and category == "convert":
            return None, None, None, f"节点 {node_id} 不支持转换：NanoPi M6 版只支持转录与视频超分增强任务"
        if node.get("params") is not None and not isinstance(node["params"], dict):
            return None, None, None, f"节点 {node_id} 的 params 必须是对象"
        err = _validate_control_params(category, node.get("params") or {})
        if err:
            return None, None, None, f"节点 {node_id}：{err}"
        nodes_by_id[node_id] = node
        categories[node_id] = category

    edges = graph.get("edges")
    if not isinstance(edges, list):
        return None, None, None, "graph.edges 必须是数组"

    children = {node_id: [] for node_id in nodes_by_id}
    for in_id in input_ids:
        children[in_id] = []
    parents = {node_id: [] for node_id in nodes_by_id}
    branches = {}
    for edge in edges:
        source = edge.get("source") if isinstance(edge, dict) else None
        target = edge.get("target") if isinstance(edge, dict) else None
        if (not isinstance(source, str) or not isinstance(target, str)
                or source not in children or target not in parents):
            return None, None, None, "连线必须从输入或处理节点指向已存在的处理节点"
        if source in parents[target]:
            return None, None, None, f"重复连线：{source} → {target}"
        branch = edge.get("branch")
        if categories.get(source) == "condition":
            if branch not in ("true", "false"):
                return None, None, None, f"条件节点 {source} 的出边 branch 必须为 true 或 false"
        elif branch not in (None, "", "error") or (source in input_id_set and branch == "error"):
            return None, None, None, f"连线 {source} → {target} 的 branch 不支持"
        branches[source, target] = branch or None
        children[source].append(target)
        parents[target].append(source)

    indegree = {node_id: len(sources) for node_id, sources in parents.items()}
    queue = deque([*input_ids, *(node_id for node_id, degree in indegree.items() if degree == 0)])
    ordered = []
    while queue:
        source = queue.popleft()
        if source not in input_id_set:
            ordered.append(source)
        for target in children[source]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)

    if len(ordered) != len(nodes):
        return None, None, None, "工作流存在循环连线，无法执行"
    for node_id in ordered:
        if not parents[node_id]:
            return None, None, None, f"节点 {node_id} 缺少上游输入"
        category = categories[node_id]
        if len(parents[node_id]) > 1:
            if category != "gate":
                return None, None, None, f"节点 {node_id} 不支持多路汇合输入"
            if any(p in input_id_set for p in parents[node_id]):
                return None, None, None, f"人工确认节点 {node_id} 不能同时连接输入媒体与其他上游节点"
        if category == "condition" and not children[node_id]:
            return None, None, None, f"条件节点 {node_id} 缺少 true 或 false 出边"
        if any(branches[node_id, target] is None for target in children[node_id]):
            node = nodes_by_id[node_id]
            if category == "transcribe":
                return None, None, None, f"转录节点 {node_id} 不能连接下游处理节点"
            if category == "convert":
                mode = str((node.get("params") or {}).get("convert_mode") or "transcode").strip().lower()
                if mode != "transcode":
                    return None, None, None, f"节点 {node_id} 的转换模式 {mode} 会产出多个文件，只能作为分支末步"

    return [(node_id, nodes_by_id[node_id]) for node_id in ordered], {
        node_id: [(source, branches[source, node_id]) for source in sources]
        for node_id, sources in parents.items()
    }, input_ids, None


def _parse_steps(ordered, *, is_dag):
    parsed = []
    for index, (node_id, step) in enumerate(ordered, 1):
        category = str(step["category"]).strip().lower()
        label = f"节点 {node_id}" if is_dag else f"第 {index} 步"
        if category in CONTROL_CATEGORIES:
            parsed.append((node_id, category, dict(step.get("params") or {}), 0))
            continue
        try:
            max_retries = _parse_max_retries(step)
        except ValueError as exc:
            return None, f"{label}：{exc}"
        form = _as_form(step.get("params"))
        if config.TRANSCRIPTION_LITE and category == "transcribe":
            params, err = apply_transcription_form_params(form)
            if not err:
                err = validate_transcription_backend_guard(params) or validate_translation_provider_guard(params)
            if err:
                return None, f"{label}：{err}"
        else:
            params = _PARSERS[category](form)
        parsed.append((node_id, category, params, max_retries))
    return parsed, None


def create_chain(upload, steps, client_ip, output_root, upload_root, logger):
    """保留原有 Python 调用方的三元组。"""
    result, err = create_linear_chain(upload, steps, client_ip, output_root, upload_root, logger)
    if err:
        return None, None, err
    return result["chain_id"], result["task_ids"], None


def _canvas_nodes(canvas):
    if not isinstance(canvas, dict) or not isinstance(canvas.get("nodes"), list):
        raise ValueError("canvas_snapshot.nodes 必须是数组")
    nodes = {}
    for node in canvas["nodes"]:
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key.strip() or key in nodes:
            raise ValueError("画布节点 ID 必须是非空且唯一的字符串")
        nodes[key] = node
    if not isinstance(canvas.get("edges"), list):
        raise ValueError("canvas_snapshot.edges 必须是数组")
    for edge in canvas["edges"]:
        if not isinstance(edge, dict) or any(not isinstance(edge.get(k), str) for k in ("source", "target")):
            raise ValueError("画布连线缺少起点或终点")
    return [key for key, node in nodes.items() if workflows.node_kind(node) not in ("input", "output")]


def _default_canvas(graph):
    # 旧客户端只传执行图，为分支末端补一个公共输出节点。
    nodes = [{"id": in_id, "kind": "input"} for in_id in (graph.get("inputs") or ["input"])]
    nodes.extend({**node, "kind": node["category"]} for node in graph["nodes"])
    ids = {node["id"] for node in nodes}
    output = "output"
    while output in ids:
        output += "_"
    edges = list(graph["edges"])
    parents = {edge["source"] for edge in edges if edge.get("branch") != "error"}
    edges.extend({"source": node["id"], "target": output} for node in graph["nodes"]
                 if node["id"] not in parents)
    return {**graph, "nodes": [*nodes, {"id": output, "kind": "output"}], "edges": edges}


def create_linear_chain(upload, steps, client_ip, output_root, upload_root, logger, canvas_snapshot=None):
    err = _validate_steps(steps)
    if err:
        return None, err
    ids = [f"step_{i+1}" for i in range(len(steps))]
    if canvas_snapshot is not None:
        ids = _canvas_nodes(canvas_snapshot)
        if len(ids) != len(steps):
            return None, "画布处理节点与步骤数量不一致"
    ordered = list(zip(ids, steps))
    parents = {key: [(ids[i-1] if i else "input", None)] for i, key in enumerate(ids)}
    graph = {"nodes": [{**step, "id": key} for key, step in ordered],
             "edges": [{"source": parent, "target": key} for key, node_parents in parents.items() for parent, _ in node_parents]}
    parsed, err = _parse_steps(ordered, is_dag=False)
    if err:
        return None, err
    return _store_chain(upload, parsed, parents, client_ip, output_root, upload_root, logger,
                        is_dag=False, canvas=canvas_snapshot or _default_canvas(graph))


def create_dag_chain(upload, graph, client_ip, output_root, upload_root, logger, canvas_snapshot=None):
    ordered, parents, input_ids, err = _order_dag(graph)
    if err:
        return None, err
    if canvas_snapshot is not None and set(_canvas_nodes(canvas_snapshot)) != set(parents):
        return None, "画布处理节点 ID 与执行图不一致"
    parsed, err = _parse_steps(ordered, is_dag=True)
    if err:
        return None, err
    return _store_chain(upload, parsed, parents, client_ip, output_root, upload_root, logger,
                        is_dag=True, canvas=canvas_snapshot or _default_canvas(graph), input_ids=input_ids)


def _store_chain(upload, parsed, parents, client_ip, output_root, upload_root, logger, *, is_dag, canvas, input_ids=("input",)):
    snapshot = workflows.prepare_snapshot(canvas)
    input_id_set = set(input_ids)
    uploads = dict(upload) if isinstance(upload, dict) else {input_ids[0]: upload}
    used_inputs = {parent for node_parents in parents.values() for parent, _ in node_parents if parent in input_id_set}
    for in_id in used_inputs:
        if in_id not in uploads or not uploads[in_id]:
            return None, f"输入节点 {in_id} 缺少上传文件"

    allocated = []
    committed = False
    try:
        for _ in parsed:
            allocated.append(new_task_dirs(output_root, upload_root))

        saved_sources = {}
        tasks = []
        node_task_map = {}
        for index, (node_id, category, params, max_retries) in enumerate(parsed):
            task_id, _, upload_dir = allocated[index]
            node_task_map[node_id] = task_id
            status, video_info = "WAITING", {}
            input_parent = next((parent for parent, _ in parents[node_id] if parent in input_id_set), None)
            if input_parent is not None:
                media_dir = upload_dir / "media"
                media_dir.mkdir(parents=True, exist_ok=True)
                if input_parent not in saved_sources:
                    saved, err = save_uploaded_files([uploads[input_parent]], media_dir)
                    if err:
                        return None, err
                    if not saved:
                        return None, "没有可用的输入文件"
                    root_source = Path(saved[0]["upload_path"])
                    saved_sources[input_parent] = root_source
                else:
                    # 同一份上传内容，每个根任务拥有自己的路径，删除兄弟任务时仍可读取。
                    first_source = saved_sources[input_parent]
                    root_source = media_dir / first_source.name
                    try:
                        root_source.hardlink_to(first_source)
                    except OSError:
                        shutil.copy2(first_source, root_source)
                params, video_info = apply_media_input(category, params, root_source)
                if category == "enhance" and params.get("input_type") == "Video":
                    codec = str(video_info.get("video_codec") or "").lower()
                    if codec not in _ALLOWED_ENHANCE_CODECS:
                        return None, "仅支持 H.264/H.265/MPEG2 视频编码。"
                status = "PENDING"
            tasks.append((task_id, category, params, video_info, status, max_retries))

        task_ids = list(node_task_map.values())
        conn = db.get_connection()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                chain_id = db.create_batch("chain", connection=conn)
                run_id = workflows.insert_snapshot(conn, chain_id, snapshot)
                for index, (task_id, category, params, video_info, status, max_retries) in enumerate(tasks):
                    next_task_id = task_ids[index + 1] if not is_dag and index + 1 < len(task_ids) else None
                    db.create_task(
                        task_id, client_ip, params, video_info,
                        task_category=category, status=status, chain_step=index,
                        chain_next_task_id=next_task_id, connection=conn, max_retries=max_retries,
                    )
                    db.add_batch_item(
                        chain_id, task_id, category, item_label=f"{index + 1}.{category}",
                        connection=conn, node_id=parsed[index][0],
                    )
                for node_id, node_parents in parents.items():
                    for parent, branch in node_parents:
                        if parent not in input_id_set:
                            db.add_chain_edge(node_task_map[parent], node_task_map[node_id],
                                              branch=branch, connection=conn)
            committed = True
        finally:
            conn.close()
    finally:
        if not committed:
            for _task_id, run_dir, upload_dir in allocated:
                cleanup_task_dirs(run_dir, upload_dir)

    logger.info("Chain %s created with tasks %s", chain_id, task_ids)
    return {"chain_id": chain_id, "run_id": run_id, "task_ids": task_ids, "node_task_map": node_task_map}, None
