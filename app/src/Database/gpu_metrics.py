import datetime
import sqlite3
from typing import Dict, List

from .core import BEST_EFFORT_BUSY_TIMEOUT_MS, get_connection
from app.src.Utils.ffmpeg import get_gpu_utilization


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _isoish(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace(" ", "T", 1) if "T" not in text and " " in text else text
    if normalized.endswith("Z") or "+" in normalized[-6:] or "-" in normalized[-6:]:
        return normalized
    return f"{normalized}+00:00"


def insert_gpu_samples(samples: List[Dict]):
    rows = []
    collected_at = _now()
    for item in samples or []:
        rows.append(
            (
                collected_at,
                int(item.get("gpu_index", 0)),
                str(item.get("gpu_name", "")).strip(),
                float(item.get("utilization_gpu", 0.0)),
                float(item.get("utilization_mem", 0.0)),
                float(item.get("memory_used_mb", 0.0)),
                float(item.get("memory_total_mb", 0.0)),
                float(item.get("temperature_c", 0.0)),
            )
        )
    if not rows:
        return
    # 采样每秒一次，丢一两个点无所谓，不能为了写它把主进程的事件循环堵住。
    conn = get_connection(busy_timeout_ms=BEST_EFFORT_BUSY_TIMEOUT_MS)
    try:
        cur = conn.cursor()
        cur.executemany(
            """INSERT INTO gpu_usage_samples
               (collected_at, gpu_index, gpu_name, utilization_gpu, utilization_mem, memory_used_mb, memory_total_mb, temperature_c)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def prune_old_samples(retention_hours: int = 24):
    hours = max(int(retention_hours or 24), 1)
    cutoff = _now() - datetime.timedelta(hours=hours)
    conn = get_connection(busy_timeout_ms=BEST_EFFORT_BUSY_TIMEOUT_MS)
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM gpu_usage_samples WHERE collected_at < ?", (cutoff,))
        conn.commit()
    finally:
        conn.close()


def list_gpu_usage_series(seconds: int = 60) -> Dict:
    range_sec = max(min(int(seconds or 60), 24 * 3600), 10)
    start_at = _now() - datetime.timedelta(seconds=range_sec)

    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """SELECT collected_at, gpu_index, gpu_name, utilization_gpu, utilization_mem,
                  memory_used_mb, memory_total_mb, temperature_c
           FROM gpu_usage_samples
           WHERE collected_at >= ?
           ORDER BY collected_at ASC, gpu_index ASC""",
        (start_at,),
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()

    by_gpu = {}
    for row in rows:
        gpu_index = int(row.get("gpu_index") or 0)
        key = str(gpu_index)
        item = by_gpu.get(key)
        if item is None:
            item = {
                "gpu_index": gpu_index,
                "gpu_name": row.get("gpu_name") or "",
                "samples": [],
            }
            by_gpu[key] = item
        item["samples"].append(
            {
                "ts": _isoish(row.get("collected_at")),
                "utilization_gpu": float(row.get("utilization_gpu") or 0.0),
                "utilization_mem": float(row.get("utilization_mem") or 0.0),
                "memory_used_mb": float(row.get("memory_used_mb") or 0.0),
                "memory_total_mb": float(row.get("memory_total_mb") or 0.0),
                "temperature_c": float(row.get("temperature_c") or 0.0),
            }
        )

    series = sorted(by_gpu.values(), key=lambda item: item["gpu_index"])
    return {
        "range_seconds": range_sec,
        "series": series,
    }


def get_current_gpu_usage(max_age_seconds: int = 5) -> Dict:
    freshness_window = max(int(max_age_seconds or 5), 1)
    fresh_after = _now() - datetime.timedelta(seconds=freshness_window)

    # 优先吃采样服务写入的最新样本。管理页折线图和状态页如果走同一份数据，
    # 两边就不会出现“管理页有值，任务页却是 0%”的割裂情况。
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """SELECT collected_at, gpu_index, gpu_name, utilization_gpu, utilization_mem,
                  memory_used_mb, memory_total_mb, temperature_c
           FROM gpu_usage_samples
           WHERE collected_at >= ?
           ORDER BY collected_at DESC, gpu_index ASC""",
        (fresh_after,),
    )
    rows = [dict(row) for row in cur.fetchall()]
    conn.close()

    if rows:
        latest_ts = rows[0].get("collected_at")
        same_moment = [row for row in rows if row.get("collected_at") == latest_ts]
        is_npu_cores = len(same_moment) > 1 and all(
            str(row.get("gpu_name") or "").startswith("NPU Core") for row in same_moment
        )
        if is_npu_cores:
            avg_util = sum(float(row.get("utilization_gpu") or 0.0) for row in same_moment) / len(same_moment)
            top = same_moment[0]
            return {
                "source": "sampler",
                "collected_at": _isoish(latest_ts),
                "gpu_index": 0,
                "gpu_name": "RK3588 NPU",
                "utilization_gpu": round(avg_util, 1),
                "utilization_mem": 0.0,
                "memory_used_mb": 0.0,
                "memory_total_mb": 0.0,
                "temperature_c": float(top.get("temperature_c") or 0.0),
            }
        # 多卡时状态面板只展示一个简洁数字，这里取当下最忙的那张卡。
        # 任务页的目标是“机器现在有没有在吃 GPU”，不是完整显卡面板。
        top = max(same_moment, key=lambda row: float(row.get("utilization_gpu") or 0.0))
        return {
            "source": "sampler",
            "collected_at": _isoish(latest_ts),
            "gpu_index": int(top.get("gpu_index") or 0),
            "gpu_name": top.get("gpu_name") or "",
            "utilization_gpu": float(top.get("utilization_gpu") or 0.0),
            "utilization_mem": float(top.get("utilization_mem") or 0.0),
            "memory_used_mb": float(top.get("memory_used_mb") or 0.0),
            "memory_total_mb": float(top.get("memory_total_mb") or 0.0),
            "temperature_c": float(top.get("temperature_c") or 0.0),
        }

    direct_value = get_gpu_utilization()
    # 如果采样线程暂时没写进库，最后再直接走一次 nvidia-smi。
    # 这样即使 sampler 发生短暂中断，查询状态页也不会长期卡在 0。
    if direct_value is None:
        return {
            "source": "unavailable",
            "collected_at": None,
            "gpu_index": 0,
            "gpu_name": "",
            "utilization_gpu": None,
            "utilization_mem": None,
            "memory_used_mb": None,
            "memory_total_mb": None,
            "temperature_c": None,
        }
    return {
        "source": "nvidia-smi",
        "collected_at": _now().isoformat(),
        "gpu_index": 0,
        "gpu_name": "",
        "utilization_gpu": float(direct_value),
        "utilization_mem": None,
        "memory_used_mb": None,
        "memory_total_mb": None,
        "temperature_c": None,
    }
