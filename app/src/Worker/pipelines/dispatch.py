import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from app.src.Config import settings as config
from app.src.Database import core as db
from app.src.Notifications.events import send_event
from app.src.Utils.chain_conditions import evaluate_condition
from app.src.Utils.media_items import CONTROL_CATEGORIES, get_single_input_path

logger = logging.getLogger("PROCESSOR")


def _process_control_task(task, category, params):
    video_info = json.loads(task.get("video_info") or "{}")
    source = get_single_input_path(params, video_info)
    if not source or not Path(source).is_file():
        raise FileNotFoundError("控制节点的输入文件不存在")

    if category == "condition":
        result = evaluate_condition(params, video_info)
        video_info["condition_result"] = result
        status, progress = "COMPLETED", 100
        message = "条件判断结果：" + ("true" if result else "false")
    else:
        status, progress = "PAUSED", 0
        note = (params.get("note") or "").strip()
        message = f"等待人工确认放行：{note}" if note else "等待人工确认放行"

    task_id = task["task_id"]
    if db.update_task_status(task_id, status, progress, message, expected_status="PROCESSING",
                             result_path=source, video_info=video_info):
        send_event({
            "task_id": task_id,
            "task_category": category,
            "status": status,
            "progress": progress,
            "message": message,
            "stage": status.lower(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })


def process_task(task):
    task_id = task["task_id"]
    category = (task.get("task_category") or "enhance").lower()
    logger.info("=== Starting Task Processor: %s ===", task_id)

    try:
        params = json.loads(task["task_params"])
        category = (task.get("task_category") or params.get("task_category") or "enhance").lower()
        if category in CONTROL_CATEGORIES:
            _process_control_task(task, category, params)
            return
        db.update_task_status(task_id, "PROCESSING", 0, "Initializing...")
        send_event(
            {
                "task_id": task_id,
                "task_category": category,
                "status": "PROCESSING",
                "progress": 0,
                "message": "Initializing...",
                "stage": "prepare",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        if category == "transcribe":
            from .transcription import process_transcription_task

            logger.info("Task %s routed to transcription pipeline.", task_id)
            process_transcription_task(task)
            return
        if category == "enhance":
            from .enhancement import process_enhancement_task

            logger.info("Task %s routed to enhancement pipeline.", task_id)
            process_enhancement_task(task)
            return
        if config.TRANSCRIPTION_LITE:
            raise RuntimeError("NanoPi M6 版只支持转录与视频超分增强任务")
        if category == "convert":
            from .conversion import process_conversion_task

            logger.info("Task %s routed to conversion pipeline.", task_id)
            process_conversion_task(task)
            return
        if category == "download":
            raise RuntimeError("下载功能已移除，该任务无法执行")

        from .enhancement import process_enhancement_task

        process_enhancement_task(task)
    except Exception as exc:
        logger.error("Task failed: %s", exc, exc_info=True)
        db.update_task_status(task_id, "FAILED", message=str(exc))
        send_event(
            {
                "task_id": task_id,
                "task_category": category,
                "status": "FAILED",
                "progress": task.get("progress") or 0,
                "message": str(exc),
                "stage": "failed",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
