from flask import Blueprint, jsonify, request

from app.src.Config import settings as config
from app.src.Database import admin as db_admin
from app.src.Database import gpu_metrics as db_gpu

from ..services.admin_auth import get_admin_session
from ..services.admin_stats import build_overview
from ..services.real_ip import (
    get_trusted_proxies_raw,
    resolve_request_client_ip,
    update_trusted_proxies_raw,
)
bp = Blueprint("api_admin", __name__)


@bp.get("/api/admin/session")
def admin_session():
    session, _err = get_admin_session(request)
    return jsonify(
        {
            "ok": True,
            "auth_required": False,
            "session_id": session.get("session_id"),
            "expires_at": session.get("expires_at"),
            "client_ip": resolve_request_client_ip(request),
        }
    )


@bp.get("/api/admin/overview")
def admin_overview():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    limit = request.args.get("limit", type=int) or 200
    offset = request.args.get("offset", type=int) or 0
    status = request.args.get("status", type=str) or ""
    payload = build_overview(limit=limit, offset=offset, status=status)
    payload["real_ip_config"] = {
        "trusted_proxies": get_trusted_proxies_raw(),
        "resolved_client_ip": resolve_request_client_ip(request),
    }
    return jsonify(payload)


@bp.get("/api/admin/config/real-ip")
def admin_get_real_ip_config():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    return jsonify(
        {
            "trusted_proxies": get_trusted_proxies_raw(),
            "resolved_client_ip": resolve_request_client_ip(request),
            "from_env_default": config.REAL_IP_TRUSTED_PROXIES_RAW,
        }
    )


@bp.put("/api/admin/config/real-ip")
def admin_update_real_ip_config():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    payload = request.get_json(silent=True) or {}
    trusted_proxies = payload.get("trusted_proxies", "")
    try:
        saved = update_trusted_proxies_raw(trusted_proxies)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "trusted_proxies": saved})


@bp.post("/api/admin/tasks/<task_id>/cancel")
def admin_cancel_task(task_id: str):
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    payload = request.get_json(silent=True) or {}
    reason = str(payload.get("reason") or "已取消（管理员操作）").strip() or "已取消（管理员操作）"
    try:
        task = db_admin.cancel_task(task_id, reason=reason)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    safe_task = {
        "task_id": task.get("task_id"),
        "task_category": task.get("task_category"),
        "status": task.get("status"),
        "progress": task.get("progress"),
        "message": task.get("message"),
        "updated_at": task.get("updated_at"),
    } if isinstance(task, dict) else task
    return jsonify({"ok": True, "task": safe_task})


@bp.post("/api/admin/batches/<batch_id>/cancel")
def admin_cancel_batch(batch_id: str):
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    payload = request.get_json(silent=True) or {}
    reason = str(payload.get("reason") or "已取消（管理员操作）").strip() or "已取消（管理员操作）"
    try:
        result = db_admin.cancel_batch(batch_id, reason=reason)
    except ValueError as exc:
        message = str(exc)
        status = 404 if message == "batch not found" else 400
        return jsonify({"error": message}), status
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, **result})


@bp.delete("/api/admin/tasks/<task_id>")
def admin_delete_task(task_id: str):
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    try:
        db_admin.delete_task(task_id)
    except ValueError as exc:
        message = str(exc)
        status = 404 if message == "task not found" else 400
        return jsonify({"error": message}), status
    return jsonify({"ok": True})


@bp.delete("/api/admin/batches/<batch_id>")
def admin_delete_batch(batch_id: str):
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    try:
        payload = request.get_json(silent=True) or {}
        run_id = request.args.get("run_id", payload.get("run_id"))
        db_admin.delete_batch(batch_id, run_id=run_id)
    except db_admin.WorkflowConflict as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        message = str(exc)
        status = 404 if message == "batch not found" else 400
        return jsonify({"error": message}), status
    return jsonify({"ok": True})


@bp.put("/api/admin/maintenance-mode")
def admin_update_maintenance_mode():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    payload = request.get_json(silent=True) or {}
    raw = payload.get("enabled", False)
    if isinstance(raw, bool):
        enabled = raw
    else:
        enabled = str(raw).strip().lower() in {"1", "true", "yes", "on", "enabled"}
    db_admin.update_worker_maintenance_mode(enabled)
    return jsonify({"ok": True, "enabled": enabled})


@bp.get("/api/admin/gpu-usage")
def admin_get_gpu_usage():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    seconds = request.args.get("seconds", type=int) or 60
    payload = db_gpu.list_gpu_usage_series(seconds=seconds)
    return jsonify(payload)
