"""释放已就绪的任务链后继，并传播分支失败。"""

import json
import logging
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from app.src.Database import core as db
from app.src.Notifications.events import send_event
from app.src.Utils.media_items import (
    AUDIO_SUFFIXES,
    IMAGE_SUFFIXES,
    VIDEO_SUFFIXES,
    apply_media_input,
)

logger = logging.getLogger("WORKER")

# 每一步能接受的输入类型。转录产出的是字幕，任何一步都接不了，所以建链时就
# 要求转录只能放在最后。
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


def _resolve_source(prev_task, next_task):
    """校验上一步的产物能不能直接喂给下一步。不合法就明确失败，不做兜底转换。"""
    raw = str(prev_task.get("result_path") or "").strip()
    if not raw:
        return None, "上一步没有产出结果文件"

    path = Path(raw)
    if not path.is_file():
        return None, f"上一步的结果文件不存在：{raw}"

    suffix = path.suffix.lower()
    if suffix == ".zip":
        return None, "上一步产出的是压缩包，链式任务要求每一步只产出单个媒体文件"

    category = str(next_task.get("task_category") or "enhance").lower()
    accepted = ACCEPTED_SUFFIXES.get(category, VIDEO_SUFFIXES)
    if suffix not in accepted:
        return None, f"上一步产出的 {suffix or '无扩展名'} 文件不能作为{category}步骤的输入"
    return path, None


def _child_ids(task):
    children = db.get_chain_children(task["task_id"])
    legacy_next = task.get("chain_next_task_id")
    return children or ([legacy_next] if legacy_next else [])


def _fail_step(task, message):
    task_id = task["task_id"]
    progress = task.get("progress") or 0
    if db.update_task_status(task_id, "FAILED", progress=progress, message=message, expected_status="WAITING"):
        _emit(task_id, task.get("task_category"), "FAILED", progress, message, "failed")


def _fail_downstream(task, reason):
    seen = {task["task_id"]}
    queue = deque(_child_ids(task))
    while queue:
        child_id = queue.popleft()
        if child_id in seen:
            continue
        seen.add(child_id)
        child = db.get_task(child_id)
        if not child:
            continue
        if child.get("status") == "WAITING":
            _fail_step(child, reason)
        queue.extend(_child_ids(child))


def _promote_child(task, child_id):
    child = db.get_task(child_id)
    if not child:
        logger.warning("Chain step %s points at missing task %s.", task["task_id"], child_id)
        return
    status = child.get("status")
    if status == "FAILED":
        _fail_downstream(child, "上游步骤失败，已跳过")
        return
    if status != "WAITING":
        return

    source, err = _resolve_source(task, child)
    if not err:
        try:
            params = json.loads(child.get("task_params") or "{}")
            if not isinstance(params, dict):
                raise ValueError("task_params must be a JSON object")
            category = str(child.get("task_category") or "enhance").lower()
            params, video_info = apply_media_input(category, params, source)
            if db.release_waiting_chain_task(child_id, params, video_info):
                logger.info("Chain step %s released with input %s", child_id, source)
            return
        except Exception as exc:
            err = f"链步骤推进失败：{exc}"
    logger.error("Chain step %s cannot start: %s", child_id, err)
    _fail_step(child, err)
    _fail_downstream(child, f"上游步骤失败：{err}")


def advance_chain(task_id):
    """一步结束后推进整条链。非链任务直接返回，对现有流程零影响。"""
    try:
        task = db.get_task(task_id)
        if not task or task.get("chain_step") is None:
            return
        status = str(task.get("status") or "").upper()
        step_no = int(task.get("chain_step") or 0) + 1
        if status == "COMPLETED":
            for child_id in _child_ids(task):
                _promote_child(task, child_id)
        elif status == "FAILED":
            _fail_downstream(task, f"上游第 {step_no} 步失败，已跳过")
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
