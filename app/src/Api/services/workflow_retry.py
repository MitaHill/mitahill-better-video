import json
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.src.Database import core as db, workflows
from app.src.Utils.media_items import apply_media_input, get_single_input_path
from app.src.Worker.chain import _resolve_source

ACTIVE_STATUSES = {"PENDING", "PROCESSING", "PAUSED"}
RETRY_MODES = ("retry_failed", "rerun")


def _blocked(reason, code):
    return {"available": False, "reason": reason, "reason_code": code}


def _available():
    return {"available": True, "reason": None, "reason_code": None}


def _readable(path):
    try:
        return bool(path and Path(path).is_file() and os.access(path, os.R_OK))
    except (OSError, ValueError, TypeError):
        return False


def _path_for_entry(task, parent, branch):
    stored = task["info"].get("upload_path")
    if not parent:
        return stored if _readable(stored) else None
    if parent["status"] != "COMPLETED":
        return None
    if parent["task_category"] == "condition":
        result = parent["info"].get("condition_result")
        if not isinstance(result, bool) or branch != ("true" if result else "false"):
            return None
    elif branch is not None:
        return None
    for candidate in (parent["result_path"], stored):
        if _readable(candidate) and _resolve_source(candidate, task)[0]:
            return candidate
    return None


def _descendants(entries, children):
    affected = set()
    pending = list(entries)
    while pending:
        task_id = pending.pop()
        if task_id not in affected:
            affected.add(task_id)
            pending.extend(children[task_id])
    return affected


def plan_retry(conn, batch_id, items):
    """在调用方的事务内为查询和写入计算同一套重试边界。"""
    statuses = {item["status"] for item in items}
    if statuses & ACTIVE_STATUSES:
        blocked = _blocked("工作流仍有排队、执行中或等待人工确认的步骤。", "active")
    elif "FAILED" not in statuses:
        blocked = _blocked("工作流当前没有失败步骤。", "no_failure")
    else:
        blocked = None
    if blocked:
        return dict.fromkeys(RETRY_MODES, blocked), {}, {}, {}

    tasks = {
        row["task_id"]: dict(row)
        for row in conn.execute("""
            SELECT tq.* FROM task_queue tq
            JOIN task_batch_items bi ON bi.task_id = tq.task_id WHERE bi.batch_id = ?
        """, (batch_id,))
    }
    children, parents = defaultdict(list), defaultdict(list)
    for edge in conn.execute("""
        SELECT e.* FROM task_chain_edges e
        WHERE e.parent_task_id IN (SELECT task_id FROM task_batch_items WHERE batch_id = ?)
           OR e.child_task_id IN (SELECT task_id FROM task_batch_items WHERE batch_id = ?)
    """, (batch_id, batch_id)):
        parent, child = edge["parent_task_id"], edge["child_task_id"]
        children[parent].append(child)
        parents[child].append((parent, edge["branch"] or None))
    for task_id, task in tasks.items():
        task["info"] = json.loads(task["video_info"] or "{}") or {}
        legacy_next = task["chain_next_task_id"]
        if not children[task_id] and legacy_next:
            children[task_id].append(legacy_next)
            parents[legacy_next].append((task_id, None))

    roots = [tid for tid in tasks if not parents[tid]]
    if (len(tasks) != len(items) or not roots or
            _descendants(roots, children) != tasks.keys() or
            any(parent not in tasks for tid in tasks for parent, _ in parents[tid])):
        blocked = _blocked("工作流任务或连线记录不完整，无法安全重启。", "invalid_graph")
        return dict.fromkeys(RETRY_MODES, blocked), {}, {}, {}

    root_inputs = {tid: _path_for_entry(tasks[tid], None, None) for tid in roots}
    rerun = (_available() if all(root_inputs.values())
             else _blocked("原始上传文件缺失或不可读，请重新选择文件。", "missing_input"))

    failed = {tid for tid, task in tasks.items() if task["status"] == "FAILED"}
    entries = {tid for tid in failed if all(parent not in failed for parent, _ in parents[tid])}
    # 失败兜底分支中可能又出现失败。它随更上游的失败入口重新推进。
    entries -= _descendants((child for tid in entries for child in children[tid]), children)
    affected = _descendants(entries, children)
    inputs = {}
    if not entries or any(len(parents[tid]) > 1 for tid in affected):
        retry = _blocked("失败步骤涉及多路汇入，无法安全确定续跑边界，请从头重跑。", "ambiguous")
    else:
        for tid in entries:
            parent, branch = parents[tid][0] if parents[tid] else (None, None)
            inputs[tid] = _path_for_entry(tasks[tid], tasks.get(parent), branch)
        retry = (_available() if all(inputs.values())
                 else _blocked("失败步骤的输入文件缺失、不可读或无法确认，请从头重跑。", "missing_input"))

    node_ids = {item["task_id"]: item["node_id"] or item["task_id"] for item in items}
    retry.update(
        reuse_node_ids=[node_ids[tid] for tid in node_ids if retry["available"]
                        and tid not in affected and tasks[tid]["status"] == "COMPLETED"],
        retry_node_ids=[node_ids[tid] for tid in node_ids if retry["available"] and tid in affected],
    )
    plans = {"retry_failed": (inputs, affected), "rerun": (root_inputs, tasks.keys())}
    return {"retry_failed": retry, "rerun": rerun}, tasks, parents, plans


def reset_workflow(batch_id, mode, run_id):
    with closing(db.get_connection()) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        batch = conn.execute("SELECT batch_category FROM task_batches WHERE batch_id=?", (batch_id,)).fetchone()
        if not batch or batch["batch_category"] != "chain":
            return False
        snapshot = conn.execute("SELECT run_id FROM workflow_snapshots WHERE batch_id=?", (batch_id,)).fetchone()
        if run_id is not None and (not snapshot or snapshot["run_id"] != run_id):
            raise workflows.WorkflowConflict("工作流运行标识已变化，请刷新页面。")

        actions, tasks, parents, plans = plan_retry(conn, batch_id, db.list_batch_items(batch_id, conn))
        if not actions[mode]["available"]:
            raise workflows.WorkflowConflict(actions[mode]["reason"])

        inputs, affected = plans[mode]
        now = datetime.now()
        attempt = now.strftime("%Y%m%d%H%M%S%f")
        for tid in affected:
            task = tasks[tid]
            params = json.loads(task["task_params"] or "{}")
            params["_workflow_attempt"] = attempt
            info = {}
            if tid in inputs:
                source = inputs[tid]
                info = task["info"]
                info.pop("condition_result", None)
                if info.get("upload_path") != source or get_single_input_path(params) != source:
                    try:
                        params, info = apply_media_input(task["task_category"], params, source)
                    except OSError as exc:
                        raise workflows.WorkflowConflict("输入文件已变化，请重新检查文件。") from exc
                    if parents[tid]:
                        parent_info = tasks[parents[tid][0][0]]["info"]
                        if parent_info.get("detected_language") is not None:
                            info["detected_language"] = parent_info["detected_language"]

            status = "PENDING" if tid in inputs else "WAITING"
            message = "等待重试" if tid in inputs else "等待上游步骤完成"
            conn.execute("""
                UPDATE task_queue
                SET status=?, message=?, stage=?, progress=0, retry_count=0,
                    unit_done=0, unit_total=0, unit_label='', result_path=NULL,
                    task_params=?, video_info=?, updated_at=?
                WHERE task_id=?
            """, (status, message, status.lower(), json.dumps(params, ensure_ascii=False),
                  json.dumps(info, ensure_ascii=False), now, tid))
            conn.execute("DELETE FROM task_control WHERE task_id=?", (tid,))
            conn.execute("DELETE FROM task_progress WHERE task_id=?", (tid,))
            conn.execute("DELETE FROM segment_progress WHERE task_id=?", (tid,))
        conn.execute("UPDATE task_batches SET updated_at=? WHERE batch_id=?", (now, batch_id))
    return True
