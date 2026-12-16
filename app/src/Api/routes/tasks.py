import io
import json
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file, url_for
from app.src.Config import settings as config
from app.src.Database import core as db
from app.src.Database import gpu_metrics as db_gpu
from app.src.Notifications.events import send_event
from app.src.Utils.media_items import task_run_directory
from app.src.Utils.preview_cache import get_preview as get_cached_preview
from app.src.Worker.chain import advance_chain

from ..constants import OUTPUT_ROOT, UPLOAD_ROOT
from ..parsers import parse_enhance_task_params
from ..services.real_ip import resolve_request_client_ip
from ..services import create_enhance_task, find_result_file
from ..services.batch_tasks import add_batch_item, create_batch

bp = Blueprint("api_tasks", __name__)
_TASK_PARAM_SENSITIVE_KEYS = {"translator_api_key"}


def _sanitize_task_params(payload):
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    for key in _TASK_PARAM_SENSITIVE_KEYS:
        if key in out and str(out.get(key) or "").strip():
            out[key] = "********"
    return out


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


@bp.post("/api/tasks")
def create_task():
    if "file" not in request.files:
        return jsonify({"error": "file is required"}), 400
    upload = request.files["file"]
    if not upload.filename:
        return jsonify({"error": "filename is required"}), 400
    params = parse_enhance_task_params(request.form)
    client_ip = resolve_request_client_ip(request)
    task_id, err = create_enhance_task(
        upload,
        params,
        client_ip,
        OUTPUT_ROOT,
        UPLOAD_ROOT,
        current_app.logger,
    )
    if err:
        return jsonify({"error": err, "task_id": task_id}), 400
    return jsonify({"task_id": task_id, "status_url": url_for("api_tasks.get_task", task_id=task_id)}), 201


@bp.post("/api/tasks/batch")
def create_tasks_batch():
    uploads = request.files.getlist("files")
    if not uploads:
        uploads = request.files.getlist("file")
    if not uploads:
        return jsonify({"error": "files are required"}), 400

    params = parse_enhance_task_params(request.form)
    client_ip = resolve_request_client_ip(request)

    task_ids = []
    errors = []
    logger = current_app.logger
    batch_id = None
    for upload in uploads:
        task_id, err = create_enhance_task(
            upload,
            params,
            client_ip,
            OUTPUT_ROOT,
            UPLOAD_ROOT,
            logger,
        )
        if task_id:
            if not batch_id:
                batch_id = create_batch("enhance")
            task_ids.append(task_id)
            add_batch_item(batch_id, task_id, "enhance", upload.filename or task_id)
        if err:
            errors.append({"filename": upload.filename, "error": err, "task_id": task_id})
    if not task_ids:
        return jsonify({"error": "批量任务创建失败", "errors": errors}), 400
    return jsonify({"batch_id": batch_id, "task_ids": task_ids, "errors": errors}), 201


@bp.get("/api/tasks/<task_id>")
def get_task(task_id):
    task = db.get_task(task_id)
    if not task:
        return jsonify(
            {
                "error": "未找到该任务。",
                "error_code": "task_not_found",
                "hint": "请确认输入的是正确的 4 位任务 ID，或者该任务已经被系统清理。",
            }
        ), 404
    task["created_at"] = _normalize_utc_timestamp(task.get("created_at"))
    task["updated_at"] = _normalize_utc_timestamp(task.get("updated_at"))
    result = find_result_file(task, OUTPUT_ROOT) if task.get("status") == "COMPLETED" else None
    task["result_available"] = result is not None
    task["result_url"] = url_for("api_tasks.download_result", task_id=task_id) if result else None
    task["task_params"] = _sanitize_task_params(json.loads(task.get("task_params", "{}")))
    task["video_info"] = json.loads(task.get("video_info", "{}"))
    task["task_progress"] = db.get_task_progress(task_id)
    task["segment_progress"] = db.get_latest_segment_progress(task_id)
    task["gpu_live"] = db_gpu.get_current_gpu_usage()
    return jsonify(task)


@bp.post("/api/tasks/<task_id>/resume")
def resume_task(task_id):
    task = db.get_task(task_id)
    if not task:
        return jsonify({"error": "未找到该任务。", "error_code": "task_not_found"}), 404
    if task["status"] != "PAUSED" or not db.resume_paused_task(task_id):
        return jsonify({"error": "只有暂停中的任务可以人工放行。"}), 400
    advance_chain(task_id)
    send_event({
        "task_id": task_id,
        "task_category": task.get("task_category"),
        "status": "COMPLETED",
        "progress": 100,
        "message": "已人工放行",
        "stage": "completed",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    return jsonify({"ok": True, "task_id": task_id, "status": "COMPLETED"}), 200


@bp.get("/api/tasks/<task_id>/preview/<kind>")
def get_preview(task_id, kind):
    if kind not in {"original", "upscaled"}:
        return jsonify({"error": "invalid preview type"}), 400
    payload, _frame = get_cached_preview(task_id, kind)
    if payload:
        resp = send_file(io.BytesIO(payload), mimetype="image/jpeg")
    else:
        task = db.get_task(task_id) or {}
        params = json.loads(task.get("task_params") or "{}")
        path = task_run_directory(OUTPUT_ROOT, task_id, params) / f"preview_{kind}.jpg"
        if not path.is_file():
            return jsonify({"error": "preview not ready"}), 404
        resp = send_file(path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@bp.get("/api/tasks/<task_id>/result")
def download_result(task_id):
    task = db.get_task(task_id)
    if not task:
        return jsonify({"error": "task not found", "error_code": "task_not_found"}), 404
    if task.get("status") != "COMPLETED":
        return jsonify({
            "error": "result not available",
            "error_code": "result_not_ready",
            "status": task.get("status"),
        }), 404
    path = find_result_file(task, OUTPUT_ROOT)
    if not path:
        return jsonify({"error": "output missing", "error_code": "result_missing"}), 404
    return send_file(path, as_attachment=True, download_name=Path(path).name)
