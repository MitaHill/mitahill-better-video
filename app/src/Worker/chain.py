"""释放已就绪的任务链后继，并传播分支失败或跳过。"""

import json
import logging
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from app.src.Database import core as db
from app.src.Notifications.events import send_event
from app.src.Utils.media_items import (
    AUDIO_SUFFIXES,
    CONTROL_CATEGORIES,
    IMAGE_SUFFIXES,
    VIDEO_SUFFIXES,
    apply_media_input,
    get_single_input_path,
)

logger = logging.getLogger("WORKER")

# 转录的字幕不能接入下游。它的失败分支接收原始输入。
ACCEPTED_SUFFIXES = {
    "enhance": VIDEO_SUFFIXES | IMAGE_SUFFIXES,
    "convert": VIDEO_SUFFIXES,
    "transcribe": VIDEO_SUFFIXES | AUDIO_SUFFIXES,
}


def _emit(task_id, category, status, progress, message, stage):
    send_event(
        {
            "task_id": task_id,
            "task_category": category,
            "status": status,
            "progress": progress,
            "message": message,
            "stage": stage,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )


def _resolve_source(raw, next_task):
    raw = str(raw or "").strip()
    if not raw:
        return None, "上一步没有产出结果文件"

    path = Path(raw)
    if not path.is_file():
        return None, f"上一步的结果文件不存在：{raw}"

    suffix = path.suffix.lower()
    if suffix == ".zip":
        return None, "上一步产出的是压缩包，链式任务要求每一步只产出单个媒体文件"

    category = str(next_task.get("task_category") or "enhance").lower()
    accepted = (VIDEO_SUFFIXES | AUDIO_SUFFIXES | IMAGE_SUFFIXES if category in CONTROL_CATEGORIES
                else ACCEPTED_SUFFIXES.get(category, VIDEO_SUFFIXES))
    if suffix not in accepted:
        return None, f"上一步产出的 {suffix or '无扩展名'} 文件不能作为{category}步骤的输入"
    return path, None


def _child_edges(task):
    children = db.get_chain_child_edges(task["task_id"])
    legacy_next = task.get("chain_next_task_id")
    return children or ([{"child_task_id": legacy_next, "branch": None}] if legacy_next else [])


def _finish_waiting_step(task, status, message, origin):
    task_id = task["task_id"]
    progress = 100 if status == "SKIPPED" else task.get("progress") or 0
    if db.update_task_status(task_id, status, progress=progress, message=message,
                             expected_status="WAITING", chain_origin=origin):
        _emit(task_id, task.get("task_category"), status, progress, message, status.lower())
        return True
    return False


def _edge_is_dead(parent, branch):
    if not parent:
        return True
    status = parent.get("status")
    branch = branch or None
    if status == "SKIPPED":
        return True
    if status == "FAILED":
        if branch == "error" and not db.is_task_cancel_requested(parent["task_id"]):
            return False
        return True
    if status == "COMPLETED":
        if parent.get("task_category") == "condition":
            result = json.loads(parent.get("video_info") or "{}").get("condition_result")
            if isinstance(result, bool):
                return branch != ("true" if result else "false")
            return True
        return branch is not None
    return False


def _has_live_parent_edge(task_id):
    getter = getattr(db, "get_chain_parent_edges", None)
    if getter is None:
        return False
    parent_edges = getter(task_id)
    if len(parent_edges) <= 1:
        return False
    for edge in parent_edges:
        parent = db.get_task(edge["parent_task_id"])
        if not _edge_is_dead(parent, edge.get("branch")):
            return True
    return False


def _cascade(edges, status, reason, origin):
    seen = set()
    queue = deque(edges)
    while queue:
        child_id = queue.popleft()["child_task_id"]
        if child_id in seen:
            continue
        seen.add(child_id)
        child = db.get_task(child_id)
        if not child or child["status"] in {"PENDING", "PROCESSING", "PAUSED"}:
            continue
        if child["status"] == "WAITING":
            if _has_live_parent_edge(child_id):
                continue
            _finish_waiting_step(child, status, reason, origin)
        queue.extend(_child_edges(child))


def _promote_child(task, child_id, raw_source, origin):
    child = db.get_task(child_id)
    if not child:
        logger.warning("Chain step %s points at missing task %s.", task["task_id"], child_id)
        return
    status = child.get("status")
    if status == "FAILED":
        _advance_task(child, origin)
        return
    if status != "WAITING":
        return

    source, err = _resolve_source(raw_source, child)
    if not err:
        try:
            params = json.loads(child.get("task_params") or "{}")
            if not isinstance(params, dict):
                raise ValueError("task_params must be a JSON object")
            category = str(child.get("task_category") or "enhance").lower()
            params, video_info = apply_media_input(category, params, source)
            parent_info = json.loads(task.get("video_info") or "{}")
            if parent_info.get("detected_language") is not None:
                video_info["detected_language"] = parent_info["detected_language"]
            if db.release_waiting_chain_task(child_id, params, video_info, chain_origin=origin):
                logger.info("Chain step %s released with input %s", child_id, source)
            return
        except Exception as exc:
            err = f"链步骤推进失败：{exc}"
    logger.error("Chain step %s cannot start: %s", child_id, err)
    if _finish_waiting_step(child, "FAILED", err, origin):
        _cascade(_child_edges(child), "FAILED", f"上游步骤失败：{err}", origin)


def _advance_task(task, origin=None):
    status = task["status"]
    if status not in {"COMPLETED", "FAILED", "SKIPPED"}:
        return
    # 同一批次原地重试后，旧步骤的结束事件不能覆盖新一轮的 WAITING 节点。
    origin = origin or (task["task_id"], task.get("updated_at"))
    edges = _child_edges(task)
    if not edges:
        return
    if status == "SKIPPED":
        _cascade(edges, "SKIPPED", task.get("message") or "上游步骤已跳过", origin)
        return

    if status == "FAILED":
        if not any(edge["branch"] == "error" for edge in edges) or db.is_task_cancel_requested(task["task_id"]):
            step_no = int(task["chain_step"]) + 1
            _cascade(edges, "FAILED", f"上游第 {step_no} 步失败，已跳过", origin)
            return
        branch = "error"
        source = get_single_input_path(json.loads(task.get("task_params") or "{}"))
        skip_reason = "上游失败，已转入兜底分支"
    else:
        branch = None
        if task.get("task_category") == "condition":
            result = json.loads(task.get("video_info") or "{}").get("condition_result")
            if not isinstance(result, bool):
                raise ValueError("已完成的条件节点缺少布尔结果")
            branch = "true" if result else "false"
        source = task.get("result_path")
        skip_reason = "未命中分支条件"

    _cascade((edge for edge in edges if (edge["branch"] or None) != branch), "SKIPPED", skip_reason, origin)
    for edge in edges:
        if (edge["branch"] or None) == branch:
            _promote_child(task, edge["child_task_id"], source, origin)


def advance_chain(task_id):
    """一步结束后推进整条链。非链任务直接返回，对现有流程零影响。"""
    try:
        task = db.get_task(task_id)
        if not task or task.get("chain_step") is None:
            return
        _advance_task(task)
    except Exception as exc:
        logger.error("Unexpected error advancing chain for task %s: %s", task_id, exc, exc_info=True)


def recover_chains():
    """启动时补一次推进，防止上一步刚写完 COMPLETED 就断电留下挂死的 WAITING。"""
    try:
        pending = db.list_chain_tasks_to_advance()
    except Exception as exc:
        logger.error("Failed to scan chains during startup: %s", exc)
        return
    for task in pending:
        try:
            advance_chain(task["task_id"])
        except Exception as exc:
            logger.error("Failed to recover chain for task %s: %s", task.get("task_id"), exc, exc_info=True)
