import datetime
import hashlib
import secrets
import sqlite3
from collections import deque
from typing import Dict, List, Optional

from werkzeug.security import check_password_hash, generate_password_hash

from app.src.Utils.client_ip import describe_ip

from .core import get_connection
from . import core as db_core


_SETTINGS_ADMIN_PASSWORD_HASH = "admin_password_hash"
_SETTINGS_REAL_IP_TRUSTED_PROXIES = "real_ip_trusted_proxies"
_SETTINGS_WORKER_MAINTENANCE_MODE = "worker_maintenance_mode"


def _now():
    return datetime.datetime.now()


def get_setting(key: str) -> Optional[str]:
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT value FROM app_settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return row["value"] if row else None


def set_setting(key: str, value: str):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO app_settings (key, value, updated_at)
           VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET
             value = excluded.value,
             updated_at = excluded.updated_at""",
        (key, value, _now()),
    )
    conn.commit()
    conn.close()


def ensure_admin_password(initial_password: str):
    current = get_setting(_SETTINGS_ADMIN_PASSWORD_HASH)
    if current:
        return
    safe_initial = (initial_password or "").strip() or "change_me_please"
    set_setting(_SETTINGS_ADMIN_PASSWORD_HASH, generate_password_hash(safe_initial))


def verify_admin_password(password: str) -> bool:
    hashed = get_setting(_SETTINGS_ADMIN_PASSWORD_HASH)
    if not hashed:
        return False
    return check_password_hash(hashed, password or "")


def update_admin_password(new_password: str):
    set_setting(_SETTINGS_ADMIN_PASSWORD_HASH, generate_password_hash(new_password))


def ensure_real_ip_trusted_proxies(default_value: str):
    current = get_setting(_SETTINGS_REAL_IP_TRUSTED_PROXIES)
    if current is not None and str(current).strip() != "":
        return
    set_setting(_SETTINGS_REAL_IP_TRUSTED_PROXIES, (default_value or "").strip())


def get_real_ip_trusted_proxies(default_value: str = "") -> str:
    current = get_setting(_SETTINGS_REAL_IP_TRUSTED_PROXIES)
    if current is None or str(current).strip() == "":
        return (default_value or "").strip()
    return str(current).strip()


def update_real_ip_trusted_proxies(value: str):
    set_setting(_SETTINGS_REAL_IP_TRUSTED_PROXIES, (value or "").strip())


def get_worker_maintenance_mode(default: bool = False) -> bool:
    raw = get_setting(_SETTINGS_WORKER_MAINTENANCE_MODE)
    if raw is None:
        return bool(default)
    value = str(raw).strip().lower()
    return value in {"1", "true", "yes", "on", "enabled"}


def update_worker_maintenance_mode(enabled: bool):
    set_setting(_SETTINGS_WORKER_MAINTENANCE_MODE, "1" if bool(enabled) else "0")


def _hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def prune_expired_sessions():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (_now(),))
    conn.commit()
    conn.close()


def create_admin_session(client_ip: str, user_agent: str, ttl_hours: float = 24.0) -> Dict[str, str]:
    prune_expired_sessions()
    token = secrets.token_urlsafe(48)
    session_id = secrets.token_hex(16)
    created_at = _now()
    expires_at = created_at + datetime.timedelta(hours=max(0.25, float(ttl_hours or 24.0)))

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO admin_sessions
           (session_id, token_hash, created_at, expires_at, client_ip, user_agent)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (session_id, _hash_token(token), created_at, expires_at, client_ip, user_agent),
    )
    conn.commit()
    conn.close()
    return {
        "session_id": session_id,
        "token": token,
        "expires_at": expires_at.isoformat(),
    }


def get_admin_session_by_token(token: str):
    if not token:
        return None
    prune_expired_sessions()
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM admin_sessions WHERE token_hash = ?",
        (_hash_token(token),),
    )
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def delete_session_by_token(token: str):
    if not token:
        return
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (_hash_token(token),))
    conn.commit()
    conn.close()


def delete_all_sessions():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM admin_sessions")
    conn.commit()
    conn.close()


def get_task_counts() -> Dict[str, int]:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT status, COUNT(1) FROM task_queue GROUP BY status")
    rows = cur.fetchall()
    cur.execute("SELECT COUNT(1) FROM task_queue")
    total = int(cur.fetchone()[0])
    conn.close()

    counts = {"PENDING": 0, "PROCESSING": 0, "COMPLETED": 0, "FAILED": 0, "TOTAL": total}
    for status, count in rows:
        counts[str(status)] = int(count)
    return counts


def list_tasks(limit: int = 200, offset: int = 0, status: str = "") -> List[Dict]:
    safe_limit = min(max(int(limit or 200), 1), 1000)
    safe_offset = max(int(offset or 0), 0)
    status = (status or "").strip().upper()

    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    if status:
        cur.execute(
            """SELECT tq.task_id, tq.created_at, tq.updated_at, tq.client_ip, tq.task_category,
                      tq.status, tq.progress, tq.message, bi.batch_id
               FROM task_queue tq
               LEFT JOIN task_batch_items bi ON bi.task_id = tq.task_id
               WHERE tq.status = ?
               ORDER BY tq.created_at DESC
               LIMIT ? OFFSET ?""",
            (status, safe_limit, safe_offset),
        )
    else:
        cur.execute(
            """SELECT tq.task_id, tq.created_at, tq.updated_at, tq.client_ip, tq.task_category,
                      tq.status, tq.progress, tq.message, bi.batch_id
               FROM task_queue tq
               LEFT JOIN task_batch_items bi ON bi.task_id = tq.task_id
               ORDER BY tq.created_at DESC
               LIMIT ? OFFSET ?""",
            (safe_limit, safe_offset),
        )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()

    for row in rows:
        row["ip_info"] = describe_ip(row.get("client_ip") or "")
    return rows


def _batch_status(children: List[Dict]) -> str:
    statuses = [str(item.get("status") or "").upper() for item in children]
    if not statuses:
        return "PENDING"
    if all(status == "COMPLETED" for status in statuses):
        return "COMPLETED"
    if any(status in {"PENDING", "PROCESSING"} for status in statuses):
        return "PROCESSING"
    if any(status == "FAILED" for status in statuses):
        return "FAILED"
    return "PROCESSING"


def list_batches(limit: int = 200, status: str = "") -> List[Dict]:
    safe_limit = min(max(int(limit or 200), 1), 1000)
    status = (status or "").strip().upper()
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """SELECT b.batch_id, b.batch_category, b.created_at, b.updated_at,
                  bi.task_id, bi.item_label, tq.status, tq.progress, tq.message
           FROM task_batches b
           LEFT JOIN task_batch_items bi ON bi.batch_id = b.batch_id
           LEFT JOIN task_queue tq ON tq.task_id = bi.task_id
           ORDER BY b.created_at DESC, bi.created_at ASC
           LIMIT ?""",
        (safe_limit * 100,),
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()

    batches = {}
    for row in rows:
        batch_id = row["batch_id"]
        batch = batches.setdefault(
            batch_id,
            {
                "row_type": "batch",
                "batch_id": batch_id,
                "task_id": batch_id,
                "task_category": row.get("batch_category") or "batch",
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
                "client_ip": "-",
                "children": [],
            },
        )
        if row.get("task_id"):
            batch["children"].append(
                {
                    "task_id": row.get("task_id"),
                    "status": row.get("status") or "PENDING",
                    "progress": int(row.get("progress") or 0),
                    "message": row.get("message") or "",
                    "item_label": row.get("item_label") or "",
                }
            )

    result = []
    for batch in batches.values():
        children = batch["children"]
        progress_values = [max(0, min(100, int(item.get("progress") or 0))) for item in children]
        batch["status"] = _batch_status(children)
        batch["progress"] = round(sum(progress_values) / len(progress_values)) if progress_values else 0
        done = len([item for item in children if item.get("status") == "COMPLETED"])
        batch["message"] = f"{done}/{len(children)} 个子任务已完成"
        if status and batch["status"] != status:
            continue
        result.append(batch)
        if len(result) >= safe_limit:
            break
    return result


def get_ip_access_stats(limit: int = 200) -> List[Dict]:
    safe_limit = min(max(int(limit or 200), 1), 2000)
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """SELECT client_ip, COUNT(1) AS visit_count,
                  SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_count,
                  SUM(CASE WHEN status = 'PROCESSING' THEN 1 ELSE 0 END) AS processing_count,
                  SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) AS completed_count,
                  SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END) AS failed_count,
                  MAX(updated_at) AS last_seen
           FROM task_queue
           GROUP BY client_ip
           ORDER BY visit_count DESC, last_seen DESC
           LIMIT ?""",
        (safe_limit,),
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()

    for row in rows:
        row["ip_info"] = describe_ip(row.get("client_ip") or "")
    return rows


def cancel_task(task_id: str, reason: str = "已取消（管理员操作）") -> Dict:
    safe_task_id = str(task_id or "").strip()
    if not safe_task_id:
        raise ValueError("task_id is required")

    task = db_core.get_task(safe_task_id)
    if not task:
        raise ValueError("task not found")

    status = str(task.get("status") or "").upper()
    if status in {"COMPLETED", "FAILED"}:
        return task

    db_core.request_task_cancel(safe_task_id, reason=reason)
    # 尚未入队的链步骤不会经过 Worker，取消时必须同时终止其后继。
    queue = deque([task])
    seen = {safe_task_id}
    while queue:
        current = queue.popleft()
        children = db_core.get_chain_children(current["task_id"])
        if not children and current.get("chain_next_task_id"):
            children = [current["chain_next_task_id"]]
        for child_id in children:
            if child_id in seen:
                continue
            seen.add(child_id)
            child = db_core.get_task(child_id)
            if not child:
                continue
            if str(child.get("status") or "").upper() in {"WAITING", "PENDING"}:
                db_core.request_task_cancel(child_id, reason=reason)
            queue.append(child)
    latest = db_core.get_task(safe_task_id)
    return latest or task


def cancel_batch(batch_id: str, reason: str = "已取消（管理员操作）") -> Dict:
    safe_batch_id = str(batch_id or "").strip()
    if not safe_batch_id:
        raise ValueError("batch_id is required")

    batch = db_core.get_batch(safe_batch_id)
    if not batch:
        raise ValueError("batch not found")

    items = db_core.list_batch_items(safe_batch_id)
    canceled = []
    for item in items:
        task_id = item.get("task_id")
        status = str(item.get("status") or "").upper()
        # WAITING 是链上还没轮到的步骤，取消批次时必须一并终止，否则会一直挂着
        if task_id and status in {"PENDING", "PROCESSING", "WAITING"}:
            cancel_task(task_id, reason=reason)
            canceled.append(task_id)
    return {"batch_id": safe_batch_id, "canceled_task_ids": canceled}


def delete_task(task_id: str) -> None:
    safe_task_id = str(task_id or "").strip()
    if not safe_task_id:
        raise ValueError("task_id is required")

    task = db_core.get_task(safe_task_id)
    if not task:
        raise ValueError("task not found")

    status = str(task.get("status") or "").upper()
    if status not in {"COMPLETED", "FAILED"}:
        raise ValueError("only completed or failed tasks can be deleted")

    db_core.delete_task(safe_task_id)


def delete_batch(batch_id: str) -> None:
    safe_batch_id = str(batch_id or "").strip()
    if not safe_batch_id:
        raise ValueError("batch_id is required")

    batch = db_core.get_batch(safe_batch_id)
    if not batch:
        raise ValueError("batch not found")

    items = db_core.list_batch_items(safe_batch_id)
    active = [
        item.get("task_id")
        for item in items
        if str(item.get("status") or "").upper() in {"PENDING", "PROCESSING", "WAITING"}
    ]
    if active:
        raise ValueError("批次中存在排队中或处理中的任务")

    db_core.delete_tasks([item.get("task_id") for item in items])
    db_core.delete_batch(safe_batch_id)
