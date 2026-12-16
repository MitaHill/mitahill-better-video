import datetime
import json
import sqlite3
import tempfile
from contextlib import closing
import zipfile
from pathlib import Path

from app.src.Database import core as db, workflows
from app.src.Utils.media_items import CONTROL_CATEGORIES

from ..constants import OUTPUT_ROOT
from .enhance_tasks import find_result_file
from .workflow_retry import plan_retry


def create_batch(batch_category):
    return db.create_batch(batch_category)


def add_batch_item(batch_id, task_id, task_category, item_label=""):
    db.add_batch_item(batch_id, task_id, task_category, item_label)


def _normalize_utc_timestamp(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace(" ", "T", 1) if "T" not in text and " " in text else text
    if normalized.endswith("Z") or "+" in normalized[-6:] or "-" in normalized[-6:]:
        return normalized
    return f"{normalized}+00:00"


def _read_batch(batch_id, *, include_actions=False):
    # 同一读事务取得运行标识、连线和节点，不把已复用编号的两次运行拼在一起。
    with closing(db.get_connection()) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        batch = conn.execute("SELECT * FROM task_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if not batch:
            return None, None, [], None
        snapshot = conn.execute("SELECT * FROM workflow_snapshots WHERE batch_id=?", (batch_id,)).fetchone()
        items = db.list_batch_items(batch_id, connection=conn)
        actions = None
        if include_actions and batch["batch_category"] == "chain":
            actions, *_ = plan_retry(conn, batch_id, items)
        return dict(batch), snapshot, items, actions


def _result_paths(items, output_root):
    files = {}
    for item in items:
        if item["status"] != "COMPLETED" or item["task_category"] in CONTROL_CATEGORIES:
            continue
        path = find_result_file(item, output_root)
        if path:
            files[item["task_id"]] = path
    return files


def _outputs(graph, items, files):
    by_node = {item["node_id"]: item["task_id"] for item in items}
    outputs = {node["id"]: [] for node in graph["nodes"] if workflows.node_kind(node) == "output"}
    for edge in graph["edges"]:
        target = edge["target"]
        task_id = by_node.get(edge["source"])
        if target in outputs and task_id in files and task_id not in outputs[target]:
            outputs[target].append(task_id)
    return outputs


def get_output_files(batch_id, node_id, output_root):
    _, snapshot, items, _ = _read_batch(batch_id)
    if not snapshot:
        return None
    files = _result_paths(items, output_root)
    outputs = _outputs(json.loads(snapshot["submitted_graph_json"]), items, files)
    if node_id not in outputs:
        return None
    return [(key, files[key]) for key in outputs[node_id]]


def get_batch_status(batch_id, *, event=None, include_canvas=False, output_root=OUTPUT_ROOT):
    batch, snapshot, children, actions = _read_batch(batch_id, include_actions=True)
    if not batch or (include_canvas and batch["batch_category"] != "chain"):
        return None
    files = _result_paths(children, output_root)
    progress_values = []
    child_payload = []
    batch_updated_at = _normalize_utc_timestamp(batch.get("updated_at"))
    for item in children:
        status = item["status"] or "PENDING"
        detail = {key: item[key] for key in ("stage", "unit_done", "unit_total", "unit_label", "progress")}
        child_updated_at = _normalize_utc_timestamp(item["updated_at"])
        # 逐帧事件可能早于 Worker 的下一次定时落库，仅覆盖本次广播的对应节点，并同步事件时间戳以拦截旧轮询回写。
        if event and event.get("task_id") == item["task_id"] and event.get("status") == status:
            detail.update({key: event[key] for key in detail if key in event})
            event_updated_at = _normalize_utc_timestamp(event.get("updated_at"))
            if event_updated_at and (not child_updated_at or event_updated_at > child_updated_at):
                child_updated_at = event_updated_at
                if not batch_updated_at or event_updated_at > batch_updated_at:
                    batch_updated_at = event_updated_at
        progress = int(detail["progress"] or 0)
        progress_values.append(max(0, min(100, progress)))
        child_payload.append({
            "task_id": item["task_id"], "node_id": item["node_id"],
            "task_category": item["task_category"], "item_label": item["item_label"] or "",
            "status": status, "progress": progress, "message": item["message"] or "",
            "stage": (detail["stage"] or "processing") if status == "PROCESSING" else status.lower(),
            "unit_done": detail["unit_done"] or 0, "unit_total": detail["unit_total"] or 0,
            "unit_label": detail["unit_label"] or "", "result_available": item["task_id"] in files,
            "retry_count": item["retry_count"] or 0, "max_retries": item["max_retries"] or 0,
            "condition_result": json.loads(item["condition_info"] or "{}").get("condition_result"),
            "updated_at": child_updated_at,
        })

    status = db.summarize_batch_status(child_payload)
    progress = round(sum(progress_values) / len(progress_values)) if progress_values else 0
    message = f"{len([c for c in child_payload if c['status'] == 'COMPLETED'])}/{len(child_payload)} 个子任务已完成"
    if status == "FAILED":
        message = "批次中存在失败任务"
    elif status == "COMPLETED":
        message = "批次任务已完成"
    elif status == "PAUSED":
        message = "批次等待人工确认放行"

    result = {
        "is_batch": True,
        "batch_id": batch_id,
        "task_id": batch_id,
        "task_category": batch.get("batch_category") or "batch",
        "status": status,
        "progress": progress,
        "message": message,
        "created_at": _normalize_utc_timestamp(batch.get("created_at")),
        "updated_at": batch_updated_at,
        "children": child_payload,
    }
    if batch["batch_category"] == "chain":
        graph = json.loads(snapshot["submitted_graph_json"]) if snapshot else None
        result["run_id"] = snapshot["run_id"] if snapshot else None
        result["run_actions"] = actions
        result["legacy"] = snapshot is None
        outputs = _outputs(graph, children, files) if graph else {}
        result["output_nodes"] = [
            {"node_id": key, "task_ids": ids, "result_count": len(ids), "result_available": bool(ids)}
            for key, ids in outputs.items()
        ]
        if include_canvas:
            result.update(
                chain_id=batch_id, submitted_graph=graph,
                layout=json.loads(snapshot["layout_json"]) if snapshot else None,
                layout_revision=snapshot["layout_revision"] if snapshot else None,
                input_meta=json.loads(snapshot["input_meta_json"] or "null") if snapshot else None,
                node_task_map={i["node_id"]: i["task_id"] for i in children if i["node_id"]},
            )
    return result


def make_batch_result_zip(batch_id, output_root):
    batch = get_batch_status(batch_id)
    if not batch:
        return None, "批次不存在"
    if batch["status"] != "COMPLETED":
        unfinished = [
            f"{item['task_id']}({item['status']})"
            for item in batch["children"]
            if item["status"] not in {"COMPLETED", "SKIPPED"}
        ]
        detail = "、".join(unfinished) if unfinished else "存在未完成任务"
        return None, f"批次尚未全部完成：{detail}"

    files = []
    missing = []
    for child in batch["children"]:
        if child["status"] == "SKIPPED" or child.get("task_category") in CONTROL_CATEGORIES:
            continue
        task = db.get_task(child["task_id"])
        if not task:
            missing.append(child["task_id"])
            continue
        path = find_result_file(task, output_root)
        if not path:
            missing.append(child["task_id"])
            continue
        files.append((child, path))
    if missing:
        return None, f"子任务结果文件缺失：{', '.join(missing)}"

    tmp = tempfile.NamedTemporaryFile(prefix=f"batch_{batch_id}_", suffix=".zip", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    used_names = set()
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for child, path in files:
            task_id = child["task_id"]
            label = Path(child.get("item_label") or path.name).stem or task_id
            arcname = f"{task_id}_{label}{path.suffix}"
            # 文件名来自用户上传内容，重复时保留任务 ID 兜底
            if arcname in used_names:
                arcname = f"{task_id}_{path.name}"
            used_names.add(arcname)
            zf.write(path, arcname)
        manifest = {
            "batch_id": batch_id,
            "created_at": datetime.datetime.now().isoformat(),
            "children": batch["children"],
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return tmp_path, None
