import json
import logging
from datetime import datetime, timezone

from app.src.Config import settings as config
from app.src.Database import core as db
from app.src.Notifications.events import send_event

from .transcription import process_transcription_task

logger = logging.getLogger("PROCESSOR")


def process_task(task):
    task_id = task["task_id"]
    category = (task.get("task_category") or "enhance").lower()
    logger.info("=== Starting Task Processor: %s ===", task_id)

    try:
        db.update_task_status(task_id, "PROCESSING", 0, "Initializing...")
        params = json.loads(task["task_params"])
        category = (task.get("task_category") or params.get("task_category") or "enhance").lower()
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
