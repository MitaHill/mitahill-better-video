import json
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from app.src.Config import settings as config
from app.src.Database import admin as db_admin
from app.src.Database import core as db
from app.src.Notifications.events import send_event
from app.src.Utils.media_items import CONTROL_CATEGORIES

from .chain import advance_chain, recover_chains
from .pipelines.dispatch import process_task

logger = logging.getLogger("WORKER")
TASK_PROCESS_POLL_SECONDS = 1
TASK_PROCESS_COMPLETION_GRACE_SECONDS = 5
_active_process = None


def _resolve_task_input_paths(task_id: str, params: dict, video_info: dict, output_root: Path, upload_root: Path):
    """收集任务对应的所有输入源文件路径，兼容单文件与多文件列表。"""
    paths = []
    for key in ("video_files", "media_files"):
        items = params.get(key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("upload_path"):
                    paths.append(Path(item["upload_path"]))
                elif isinstance(item, str) and item.strip():
                    paths.append(Path(item))
    if paths:
        return paths

    upload_path = params.get("upload_path") or video_info.get("upload_path")
    if upload_path:
        return [Path(upload_path)]

    filename = params.get("filename") or video_info.get("filename")
    if filename:
        run_dir = output_root / f"run_{task_id}"
        primary = run_dir / filename
        if primary.exists():
            return [primary]
        candidate = upload_root / f"run_{task_id}" / filename
        if candidate.exists():
            return [candidate]
        return [primary]
    return []


def recover_tasks():
    """Check for interrupted tasks on startup and reset or fail them."""
    logger.info("Scanning for interrupted tasks during startup...")
    tasks = db.get_unfinished_tasks()
    output_root = Path("/workspace/storage/output")
    upload_root = Path("/workspace/storage/upload")

    for task in tasks:
        task_id = task["task_id"]
        try:
            params = json.loads(task["task_params"] or "{}")
            video_info = json.loads(task.get("video_info") or "{}")
            input_paths = _resolve_task_input_paths(task_id, params, video_info, output_root, upload_root)
            if not input_paths:
                raise FileNotFoundError("Source file path missing from task metadata")
            missing = [path for path in input_paths if not path.exists()]
            if not missing:
                logger.info("Task Recovery: Task %s has source file(s). Resetting to PENDING.", task_id)
                db.update_task_status(task_id, "PENDING", 0, "Recovered from system restart.")
            else:
                logger.warning("Task Recovery: Task %s source missing at %s.", task_id, missing[0])
                raise FileNotFoundError(f"Source file missing: {missing[0]}")
        except Exception as exc:
            logger.error("Failed to recover task %s: %s", task_id, exc)
            if task.get("chain_step") is not None:
                # 保留链指针，让 recover_chains 将失败传给所有后继。
                db.update_task_status(task_id, "FAILED", message=f"Recovery failed: {exc}")
            else:
                db.update_task_status(task_id, "FAILED", message=f"Recovery failed: {exc}")


def _terminate_process(process, task_id: str, reason: str):
    if process is None:
        return
    already_exited = process.poll() is not None
    if not already_exited:
        logger.warning("Stopping task process %s for task %s: %s", process.pid, task_id, reason)
    # 即使任务主进程已退出，也清理整个进程组，防止遗留 ffmpeg / whisper-cli 等子进程继续占用资源。
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if already_exited:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning("Task process %s did not stop after SIGKILL", process.pid)


def _mark_task_failed(task_id: str, message: str):
    task = db.get_task(task_id) or {}
    if task.get("status") != "PROCESSING":
        return
    if not db.update_task_status(task_id, "FAILED", progress=task.get("progress") or 0,
                                 message=message, expected_status="PROCESSING"):
        return
    send_event(
        {
            "task_id": task_id,
            "task_category": task.get("task_category"),
            "status": "FAILED",
            "progress": task.get("progress") or 0,
            "message": message,
            "stage": "failed",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )


def _mark_process_exit(task_id: str, returncode: int):
    logger.error("Task process for %s exited unexpectedly with code %s", task_id, returncode)
    _mark_task_failed(task_id, f"Task process exited unexpectedly (code {returncode}).")


def _run_task_process(task_id: str):
    global _active_process

    task_script = Path(__file__).with_name("task_entrypoint.py")
    try:
        _active_process = subprocess.Popen(
            [sys.executable, "-u", str(task_script), task_id],
            cwd=str(task_script.parents[2]),
            env=os.environ.copy(),
            start_new_session=True,
        )
    except OSError as exc:
        logger.error("Failed to start task process for %s: %s", task_id, exc)
        _mark_task_failed(task_id, f"Failed to start task process: {exc}")
        return
    logger.info("Task %s started in process %s.", task_id, _active_process.pid)
    skip_cleanup = False
    try:
        while True:
            returncode = _active_process.poll()
            current = db.get_task(task_id) or {}
            status = str(current.get("status") or "").upper()

            if returncode is not None:
                _mark_process_exit(task_id, returncode)
                return
            if status in {"FAILED", "PENDING"}:
                _terminate_process(_active_process, task_id, "task status is FAILED")
                skip_cleanup = True
                return
            if status in {"COMPLETED", "PAUSED", "SKIPPED"}:
                # 让任务进程发布状态事件并自行清理。
                try:
                    returncode = _active_process.wait(timeout=TASK_PROCESS_COMPLETION_GRACE_SECONDS)
                    if returncode:
                        logger.warning(
                            "Task %s was marked %s but process %s exited with code %s",
                            task_id,
                            status,
                            _active_process.pid,
                            returncode,
                        )
                    else:
                        logger.info("Task %s entered %s and process %s exited", task_id, status, _active_process.pid)
                    skip_cleanup = True
                except subprocess.TimeoutExpired:
                    _terminate_process(_active_process, task_id, "completion cleanup timed out")
                    skip_cleanup = True
                return
            time.sleep(TASK_PROCESS_POLL_SECONDS)
    finally:
        if not skip_cleanup:
            _terminate_process(_active_process, task_id, "Worker cleanup")
        _active_process = None


def _shutdown_handler(_signum, _frame):
    if _active_process is not None:
        _terminate_process(_active_process, "-", "Worker is stopping")
    raise SystemExit(0)


def _run_queued_task(task):
    task_id = task["task_id"]
    if task.get("task_category") in CONTROL_CATEGORIES:
        process_task(task)
    else:
        _run_task_process(task_id)

    current = db.get_task(task_id)
    if not current:
        return
    if current["status"] == "FAILED":
        reason = f"任务失败，等待重试：{current.get('message') or '未知错误'}"
        if db.requeue_task_for_retry(task_id, reason):
            send_event({
                "task_id": task_id,
                "task_category": current.get("task_category"),
                "status": "PENDING",
                "progress": 0,
                "message": reason,
                "stage": "retry",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            return
    advance_chain(task_id)


def worker_loop():
    logger.info("--- Worker Process Initiated ---")
    config.initialize_context()
    db.init_db()
    recover_tasks()
    recover_chains()
    signal.signal(signal.SIGTERM, _shutdown_handler)
    signal.signal(signal.SIGINT, _shutdown_handler)
    logger.info(
        "Daemon Loop Started (TTL: %sh, Segments: %ss)",
        config.TASK_TTL_HOURS,
        config.SEGMENT_TIME_SECONDS,
    )

    while True:
        if db_admin.get_worker_maintenance_mode(default=False):
            time.sleep(1)
            continue

        task = db.get_next_task_atomic()
        if task:
            _run_queued_task(task)
        else:
            time.sleep(2)


if __name__ == "__main__":
    worker_loop()
