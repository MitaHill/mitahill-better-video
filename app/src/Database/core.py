import sqlite3
import shutil
import json
import datetime
import logging
import os
from contextlib import closing
from pathlib import Path


logger = logging.getLogger("DB")
DB_PATH = Path(os.getenv("DB_PATH", "/workspace/storage/data/tasks.db"))

TASK_ROOTS = (Path("/workspace/storage/upload"), Path("/workspace/storage/output"))
DEFAULT_BUSY_TIMEOUT_MS = 30000
# 日志、GPU 采样这类“可丢”的写入用短超时：主进程跑在 eventlet 上，
# sqlite 的等锁是 C 层阻塞，等满 30s 会把整个事件循环连同 Web 服务一起冻住。
BEST_EFFORT_BUSY_TIMEOUT_MS = 2000

def _apply_pragmas(conn, busy_timeout_ms=DEFAULT_BUSY_TIMEOUT_MS):
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)};")

def get_connection(busy_timeout_ms=DEFAULT_BUSY_TIMEOUT_MS):
    timeout_ms = max(int(busy_timeout_ms), 0)
    conn = sqlite3.connect(DB_PATH, timeout=timeout_ms / 1000, check_same_thread=False)
    _apply_pragmas(conn, timeout_ms)
    return conn

def init_db():
    logger.debug(f"Initializing database at {DB_PATH}")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = get_connection()
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS task_queue
                     (task_id TEXT PRIMARY KEY,
                      created_at DATETIME,
                      updated_at DATETIME,
                      client_ip TEXT,
                      task_category TEXT,
                      status TEXT,
                      task_params TEXT,
                      video_info TEXT,
                      progress INTEGER,
                      message TEXT,
                      result_path TEXT)''')
        _ensure_columns(conn)
        c.execute("""CREATE TABLE IF NOT EXISTS task_progress
                     (task_id TEXT PRIMARY KEY,
                      total_frames INTEGER,
                      total_segments INTEGER,
                      updated_at DATETIME)""")
        c.execute("""CREATE TABLE IF NOT EXISTS segment_progress
                     (task_id TEXT,
                      segment_key TEXT,
                      segment_index INTEGER,
                      start_frame INTEGER,
                      end_frame INTEGER,
                      total_frames INTEGER,
                      last_done_frame INTEGER,
                      updated_at DATETIME,
                      PRIMARY KEY (task_id, segment_key))""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_status ON task_queue(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_created ON task_queue(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_updated ON task_queue(updated_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_progress_updated ON task_progress(updated_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_segment_progress_task ON segment_progress(task_id)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS app_settings
               (key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME)"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS admin_sessions
               (session_id TEXT PRIMARY KEY,
                token_hash TEXT UNIQUE,
                created_at DATETIME,
                expires_at DATETIME,
                client_ip TEXT,
                user_agent TEXT)"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_admin_sessions_exp ON admin_sessions(expires_at)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS app_logs
               (id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at DATETIME,
                level TEXT,
                logger_name TEXT,
                message TEXT,
                extra_json TEXT)"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_app_logs_created ON app_logs(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_app_logs_level ON app_logs(level)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS model_download_jobs
               (job_id TEXT PRIMARY KEY,
                model_id TEXT,
                backend TEXT,
                status TEXT,
                progress REAL,
                downloaded_bytes INTEGER,
                total_bytes INTEGER,
                message TEXT,
                result_json TEXT,
                error TEXT,
                request_json TEXT,
                created_at DATETIME,
                updated_at DATETIME)"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_model_download_jobs_status ON model_download_jobs(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_model_download_jobs_created ON model_download_jobs(created_at)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS task_control
               (task_id TEXT PRIMARY KEY,
                cancel_requested INTEGER DEFAULT 0,
                cancel_reason TEXT,
                updated_at DATETIME)"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS gpu_usage_samples
               (id INTEGER PRIMARY KEY AUTOINCREMENT,
                collected_at DATETIME,
                gpu_index INTEGER,
                gpu_name TEXT,
                utilization_gpu REAL,
                utilization_mem REAL,
                memory_used_mb REAL,
                memory_total_mb REAL,
                temperature_c REAL)"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_gpu_usage_samples_collected ON gpu_usage_samples(collected_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_gpu_usage_samples_gpu ON gpu_usage_samples(gpu_index)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS task_batches
               (batch_id TEXT PRIMARY KEY,
                batch_category TEXT,
                created_at DATETIME,
                updated_at DATETIME)"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS task_batch_items
               (batch_id TEXT,
                task_id TEXT,
                task_category TEXT,
                item_label TEXT,
                created_at DATETIME,
                PRIMARY KEY (batch_id, task_id))"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_batch_items_batch ON task_batch_items(batch_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_batch_items_task ON task_batch_items(task_id)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS task_chain_edges
               (parent_task_id TEXT NOT NULL REFERENCES task_queue(task_id) ON DELETE CASCADE,
                child_task_id TEXT NOT NULL REFERENCES task_queue(task_id) ON DELETE CASCADE,
                branch TEXT,
                PRIMARY KEY (parent_task_id, child_task_id))"""
        )
        if "branch" not in {row[1] for row in c.execute("PRAGMA table_info(task_chain_edges)")}:
            c.execute("ALTER TABLE task_chain_edges ADD COLUMN branch TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_task_chain_edges_child ON task_chain_edges(child_task_id)")
        from . import workflows
        workflows.init_tables(conn)
        conn.commit()
        conn.close()
        from . import app_logs
        app_logs.purge_expired_logs()
        logger.debug("Database initialized successfully.")
    except Exception as e:
        logger.critical(f"[FAILED] Failed to initialize database: {e}")
        import sys
        sys.exit(1)

def create_task(
    task_id,
    client_ip,
    task_params,
    video_info,
    task_category=None,
    status="PENDING",
    chain_step=None,
    chain_next_task_id=None,
    connection=None,
    max_retries=0,
):
    if connection is None:
        logger.info(f"Creating new task: {task_id} from {client_ip}")
    category = task_category or task_params.get("task_category") or "enhance"
    initial_status = str(status or "PENDING").strip().upper()
    initial_message = "等待上游节点" if initial_status == "WAITING" else "排队等待开始"
    conn = connection if connection is not None else get_connection()
    c = conn.cursor()
    c.execute("""INSERT INTO task_queue
                 (task_id, created_at, updated_at, client_ip, task_category, status, task_params,
                  video_info, progress, message, result_path, chain_step, chain_next_task_id, max_retries)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
              (task_id, datetime.datetime.now(), datetime.datetime.now(), client_ip, category, initial_status,
               json.dumps(task_params), json.dumps(video_info), 0, initial_message, None, chain_step,
               chain_next_task_id, max_retries))
    c.execute("DELETE FROM task_control WHERE task_id = ?", (task_id,))
    if connection is None:
        conn.commit()
        conn.close()
        logger.debug(f"Task {task_id} inserted into queue.")

def get_task(task_id):
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM task_queue WHERE task_id = ?", (task_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def get_batch(batch_id):
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM task_batches WHERE batch_id = ?", (batch_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


NORMAL_BATCH_RANGE = range(9500, 9950)
WORKFLOW_BATCH_RANGE = range(9950, 9991)


class BatchIdPoolExhausted(RuntimeError):
    def __init__(self, batch_category, pool):
        self.batch_category = batch_category
        self.capacity = len(pool)
        self.range_start = pool.start
        self.range_end = pool[-1]
        super().__init__(f"批次编号已满（{self.range_start}–{self.range_end}）")


def _occupied_ids(connection, pool):
    bounds = (str(pool.start), str(pool[-1]))
    rows = connection.execute(
        """SELECT batch_id FROM task_batches WHERE batch_id BETWEEN ? AND ?
           UNION SELECT task_id FROM task_queue WHERE task_id BETWEEN ? AND ?""",
        bounds + bounds,
    )
    return {row[0] for row in rows}


def new_batch_id(batch_category, connection):
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    pool = WORKFLOW_BATCH_RANGE if batch_category == "chain" else NORMAL_BATCH_RANGE
    occupied = _occupied_ids(connection, pool)
    for number in pool:
        if str(number) not in occupied:
            return str(number)
    raise BatchIdPoolExhausted(batch_category, pool)


def get_workflow_pool_status():
    pool = WORKFLOW_BATCH_RANGE
    with closing(get_connection()) as conn:
        used = len(_occupied_ids(conn, pool).intersection(map(str, pool)))
    return dict(capacity=len(pool), used=used, available=len(pool) - used,
                range_start=pool.start, range_end=pool[-1])


def create_batch(batch_category, connection=None):
    if connection is None:
        with closing(get_connection()) as conn, conn:
            return create_batch(batch_category, connection=conn)
    batch_id = new_batch_id(batch_category, connection)
    now = datetime.datetime.now()
    connection.execute(
        """INSERT INTO task_batches (batch_id, batch_category, created_at, updated_at)
           VALUES (?, ?, ?, ?)""",
        (batch_id, batch_category, now, now),
    )
    return batch_id


def add_batch_item(batch_id, task_id, task_category, item_label="", connection=None, node_id=None):
    conn = connection if connection is not None else get_connection()
    c = conn.cursor()
    now = datetime.datetime.now()
    c.execute(
        """INSERT OR REPLACE INTO task_batch_items
           (batch_id, task_id, task_category, item_label, created_at, node_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (batch_id, task_id, task_category, item_label, now, node_id),
    )
    c.execute("UPDATE task_batches SET updated_at = ? WHERE batch_id = ?", (now, batch_id))
    if connection is None:
        conn.commit()
        conn.close()


def list_batch_items(batch_id, connection=None):
    if connection is None:
        with closing(get_connection()) as conn:
            return list_batch_items(batch_id, conn)
    c = connection.cursor()
    c.row_factory = sqlite3.Row
    c.execute(
        """SELECT bi.batch_id, bi.task_id, bi.task_category, bi.item_label, bi.created_at, bi.node_id,
                  tq.status, tq.progress, tq.message, tq.result_path, tq.updated_at, tq.retry_count,
                  tq.max_retries, tq.stage, tq.unit_done, tq.unit_total, tq.unit_label, tq.task_params,
                  CASE WHEN bi.task_category='condition' THEN tq.video_info END AS condition_info
           FROM task_batch_items bi
           LEFT JOIN task_queue tq ON tq.task_id = bi.task_id
           WHERE bi.batch_id = ?
           ORDER BY COALESCE(tq.chain_step, 999999) ASC, bi.created_at ASC, bi.task_id ASC""",
        (batch_id,),
    )
    return [dict(row) for row in c]


def summarize_batch_status(children):
    statuses = {str(item.get("status") or "").upper() for item in children}
    if not statuses:
        return "PENDING"
    if statuses <= {"COMPLETED", "SKIPPED"}:
        return "COMPLETED"
    if "PROCESSING" in statuses:
        return "PROCESSING"
    if "PAUSED" in statuses:
        return "FAILED" if "FAILED" in statuses else "PAUSED"
    if statuses & {"PENDING", "WAITING"}:
        return "PROCESSING"
    return "FAILED" if "FAILED" in statuses else "PROCESSING"


def get_task_batch_id(task_id):
    conn = get_connection()
    c = conn.cursor()
    c.execute("SELECT batch_id FROM task_batch_items WHERE task_id = ? LIMIT 1", (task_id,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else None


def update_task_status(task_id, status, progress=None, message=None, *, expected_status=None,
                       result_path=None, video_info=None, stage=None, unit_done=0, unit_total=0, unit_label="",
                       chain_origin=None):
    logger.debug(f"Updating Task {task_id}: {status} ({progress}%) - {message}")
    conn = get_connection()
    c = conn.cursor()
    try:
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            "SELECT cancel_requested, COALESCE(cancel_reason, '') FROM task_control WHERE task_id = ?",
            (task_id,),
        )
        ctrl = c.fetchone()
        cancel_requested = bool(ctrl[0]) if ctrl else False
        cancel_reason = str(ctrl[1]).strip() if ctrl else ""
        normalized_status = str(status or "").strip().upper()
        if cancel_requested:
            if normalized_status != "FAILED":
                status = "FAILED"
            message = cancel_reason or "已取消（管理员操作）"
            progress = None
        updates = ["status = ?", "updated_at = ?"]
        params = [status, datetime.datetime.now()]
        if stage is not None and not cancel_requested:
            updates.extend(["stage = ?", "unit_done = ?", "unit_total = ?", "unit_label = ?"])
            params.extend([stage, unit_done, unit_total, unit_label])
        if progress is not None:
            updates.append("progress = ?")
            params.append(progress)
        if message is not None:
            updates.append("message = ?")
            params.append(message)
        if not cancel_requested and result_path is not None:
            updates.append("result_path = ?")
            params.append(str(result_path))
        if not cancel_requested and video_info is not None:
            updates.append("video_info = ?")
            params.append(json.dumps(video_info, ensure_ascii=False))
        params.append(task_id)

        sql = f"UPDATE task_queue SET {', '.join(updates)} WHERE task_id = ?"
        if expected_status is not None:
            sql += " AND status = ?"
            params.append(expected_status)
        if chain_origin is not None:
            sql += " AND EXISTS (SELECT 1 FROM task_queue WHERE task_id = ? AND updated_at IS ?)"
            params.extend(chain_origin)
        c.execute(sql, params)
        conn.commit()
        if expected_status is not None:
            return c.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def update_task_result(task_id, result_path):
    conn = get_connection()
    c = conn.cursor()
    try:
        c.execute("BEGIN IMMEDIATE")
        c.execute("SELECT cancel_requested FROM task_control WHERE task_id = ?", (task_id,))
        row = c.fetchone()
        if row and int(row[0] or 0) == 1:
            conn.rollback()
            return
        c.execute(
            "UPDATE task_queue SET result_path = ?, updated_at = ? WHERE task_id = ?",
            (str(result_path), datetime.datetime.now(), task_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def requeue_task_for_retry(task_id, reason):
    with closing(get_connection()) as conn, conn:
        cursor = conn.execute(
            """UPDATE task_queue
               SET retry_count = retry_count + 1, status = 'PENDING', progress = 0,
                   message = ?, result_path = NULL, stage = NULL, unit_done = 0, unit_total = 0,
                   unit_label = '', updated_at = ?
               WHERE task_id = ? AND status = 'FAILED' AND retry_count < max_retries
                 AND NOT EXISTS (SELECT 1 FROM task_control
                                 WHERE task_id = ? AND cancel_requested = 1)""",
            (reason, datetime.datetime.now(), task_id, task_id),
        )
        return cursor.rowcount > 0


def resume_paused_task(task_id):
    with closing(get_connection()) as conn, conn:
        cursor = conn.execute(
            """UPDATE task_queue
               SET status = 'COMPLETED', progress = 100, message = '已人工放行', updated_at = ?
               WHERE task_id = ? AND status = 'PAUSED'""",
            (datetime.datetime.now(), task_id),
        )
        return cursor.rowcount > 0


def update_task_params(task_id, task_params):
    if task_params is None:
        return
    conn = get_connection()
    c = conn.cursor()
    c.execute(
        "UPDATE task_queue SET task_params = ?, updated_at = ? WHERE task_id = ?",
        (json.dumps(task_params, ensure_ascii=False), datetime.datetime.now(), task_id),
    )
    conn.commit()
    conn.close()


def update_task_video_info(task_id, video_info):
    if video_info is None:
        return
    conn = get_connection()
    c = conn.cursor()
    c.execute(
        "UPDATE task_queue SET video_info = ?, updated_at = ? WHERE task_id = ?",
        (json.dumps(video_info, ensure_ascii=False), datetime.datetime.now(), task_id),
    )
    conn.commit()
    conn.close()

def delete_task_rows(conn, task_ids):
    # 旧库的边表可能没有 ON DELETE CASCADE，显式删除两端引用。
    for table, column in (
        ("task_chain_edges", "parent_task_id"), ("task_chain_edges", "child_task_id"),
        ("task_progress", "task_id"), ("segment_progress", "task_id"),
        ("task_control", "task_id"), ("task_batch_items", "task_id"), ("task_queue", "task_id"),
    ):
        conn.executemany(f"DELETE FROM {table} WHERE {column} = ?", ((i,) for i in task_ids))


def cleanup_task_files(tasks):
    # 只用删除事务取得的子任务路径。最后释放目录，避免新任务复用编号后再按旧路径删文件。
    for task in tasks:
        if task["result_path"] and task["task_category"] not in {"condition", "gate"}:
            path = Path(task["result_path"])
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                logger.warning("无法删除结果文件 %s", path, exc_info=True)
    for task in tasks:
        for root in TASK_ROOTS:
            shutil.rmtree(root / f"run_{task['task_id']}", ignore_errors=True)


def delete_task(task_id, *, require_finished=False):
    delete_tasks([task_id], require_finished=require_finished)


def delete_tasks(task_ids, *, require_finished=False):
    tasks = []
    batches = set()
    with closing(get_connection()) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        for task_id in task_ids:
            task = conn.execute(
                """SELECT tq.task_id, tq.task_category, tq.result_path, tq.status, b.batch_id, b.batch_category
                   FROM task_queue tq LEFT JOIN task_batch_items i ON tq.task_id=i.task_id
                   LEFT JOIN task_batches b ON i.batch_id=b.batch_id WHERE tq.task_id=?""", (task_id,),
            ).fetchone()
            if not task:
                if require_finished:
                    raise ValueError("task not found")
                continue
            if task["batch_category"] == "chain":
                raise ValueError("工作流子任务不可单独删除，请删除整个工作流")
            if require_finished and task["status"] not in {"COMPLETED", "FAILED", "SKIPPED"}:
                raise ValueError("仅可删除已完成、失败或跳过的任务")
            tasks.append(task)
            if task["batch_id"]:
                batches.add(task["batch_id"])
        delete_task_rows(conn, [task["task_id"] for task in tasks])
        conn.executemany("""DELETE FROM task_batches WHERE batch_id=? AND NOT EXISTS
                            (SELECT 1 FROM task_batch_items WHERE batch_id=task_batches.batch_id)""",
                         ((batch_id,) for batch_id in batches))
    cleanup_task_files(tasks)


def get_next_task_atomic():
    logger.debug("Checking for next pending task...")
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    try:
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            """SELECT tq.*
               FROM task_queue tq
               LEFT JOIN task_control tc ON tc.task_id = tq.task_id
               WHERE tq.status = 'PENDING'
                 AND COALESCE(tc.cancel_requested, 0) = 0
               ORDER BY tq.created_at ASC
               LIMIT 1"""
        )
        row = c.fetchone()
        if row:
            task_id = row['task_id']
            c.execute(
                "UPDATE task_queue SET status = 'PROCESSING', message = '正在初始化', updated_at = ? WHERE task_id = ?",
                (datetime.datetime.now(), task_id),
            )
            conn.commit()
            # 日志必须在 commit 之后写：DatabaseLogHandler 会另开一条连接写同一个库，
            # 放在 BEGIN IMMEDIATE 事务里就是跟自己的写锁互锁，要等满 busy_timeout 才继续。
            logger.info(f"Task {task_id} picked by worker.")
            return dict(row)
        else:
            conn.rollback()
            return None
    except Exception as e:
        conn.rollback()
        logger.error(f"Atomic task pick failed: {e}")
        return None
    finally:
        conn.close()

def cleanup_old_tasks(hours_ttl):
    now = datetime.datetime.now()
    finished_cutoff = now - datetime.timedelta(hours=hours_ttl)
    stuck_cutoff = now - datetime.timedelta(hours=48)
    
    conn = get_connection()
    c = conn.cursor()
    # 工作流按整批管理，不能按单个节点的完成时间清理。
    c.execute("""SELECT task_id FROM task_queue
                 WHERE ((status IN ('COMPLETED', 'FAILED', 'SKIPPED') AND COALESCE(updated_at, created_at) < ?)
                        OR COALESCE(updated_at, created_at) < ?)
                   AND NOT EXISTS (SELECT 1 FROM task_batch_items i JOIN task_batches b USING(batch_id)
                                   WHERE i.task_id=task_queue.task_id AND b.batch_category='chain')""",
              (finished_cutoff, stuck_cutoff))
    rows = c.fetchall()
    conn.close()
    if rows:
        delete_tasks([row[0] for row in rows])


def upsert_task_progress(task_id, total_frames, total_segments):
    conn = get_connection()
    c = conn.cursor()
    c.execute(
        """INSERT INTO task_progress (task_id, total_frames, total_segments, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(task_id) DO UPDATE SET
             total_frames = excluded.total_frames,
             total_segments = excluded.total_segments,
             updated_at = excluded.updated_at""",
        (task_id, total_frames, total_segments, datetime.datetime.now()),
    )
    conn.commit()
    conn.close()

def get_task_progress(task_id):
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM task_progress WHERE task_id = ?", (task_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def upsert_segment(task_id, segment_key, segment_index, start_frame, end_frame, total_frames):
    conn = get_connection()
    c = conn.cursor()
    c.execute(
        """INSERT INTO segment_progress
           (task_id, segment_key, segment_index, start_frame, end_frame, total_frames, last_done_frame, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(task_id, segment_key) DO UPDATE SET
             segment_index = excluded.segment_index,
             start_frame = excluded.start_frame,
             end_frame = excluded.end_frame,
             total_frames = excluded.total_frames""",
        (task_id, segment_key, segment_index, start_frame, end_frame, total_frames, 0, datetime.datetime.now()),
    )
    conn.commit()
    conn.close()

def update_segment_progress(task_id, segment_key, last_done_frame):
    conn = get_connection()
    c = conn.cursor()
    c.execute(
        """UPDATE segment_progress
           SET last_done_frame = ?, updated_at = ?
           WHERE task_id = ? AND segment_key = ?""",
        (last_done_frame, datetime.datetime.now(), task_id, segment_key),
    )
    conn.commit()
    conn.close()

def get_segment_progress(task_id, segment_key):
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute(
        "SELECT * FROM segment_progress WHERE task_id = ? AND segment_key = ?",
        (task_id, segment_key),
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_latest_segment_progress(task_id):
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute(
        """SELECT * FROM segment_progress
           WHERE task_id = ?
           ORDER BY (start_frame + COALESCE(last_done_frame, 0)) DESC, updated_at DESC
           LIMIT 1""",
        (task_id,),
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def _ensure_columns(conn):
    c = conn.cursor()
    c.execute("PRAGMA table_info(task_queue)")
    columns = {row[1] for row in c.fetchall()}
    for name, kind in (("stage", "TEXT"), ("unit_done", "INTEGER"), ("unit_total", "INTEGER"), ("unit_label", "TEXT")):
        if name not in columns:
            c.execute(f"ALTER TABLE task_queue ADD COLUMN {name} {kind}")
    if "updated_at" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN updated_at DATETIME")
    if "task_category" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN task_category TEXT DEFAULT 'enhance'")
    if "result_path" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN result_path TEXT")
    # chain_step 为空表示普通任务。线性链通过 chain_next_task_id 兼容旧记录。
    if "chain_step" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN chain_step INTEGER")
    if "chain_next_task_id" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN chain_next_task_id TEXT")
    if "max_retries" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN max_retries INTEGER DEFAULT 0")
    if "retry_count" not in columns:
        c.execute("ALTER TABLE task_queue ADD COLUMN retry_count INTEGER DEFAULT 0")
    conn.commit()

def get_unfinished_tasks():
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    # WAITING 是链上还没轮到的步骤，输入文件本来就不存在，交给恢复流程只会被当成
    # 源文件丢失删掉。它不占队列，等上游完成时自然会被推进。
    c.execute("SELECT * FROM task_queue WHERE status NOT IN ('COMPLETED', 'FAILED', 'SKIPPED', 'PAUSED', 'WAITING')")
    rows = c.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def add_chain_edge(parent_task_id, child_task_id, branch=None, connection=None):
    conn = connection if connection is not None else get_connection()
    try:
        conn.execute(
            "INSERT INTO task_chain_edges (parent_task_id, child_task_id, branch) VALUES (?, ?, ?)",
            (parent_task_id, child_task_id, branch),
        )
        if connection is None:
            conn.commit()
    finally:
        if connection is None:
            conn.close()


def get_chain_children(task_id):
    return [edge["child_task_id"] for edge in get_chain_child_edges(task_id)]


def get_chain_child_edges(task_id):
    conn = get_connection()
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT child_task_id, branch FROM task_chain_edges WHERE parent_task_id = ? ORDER BY child_task_id",
            (task_id,),
        )]
    finally:
        conn.close()


def get_chain_parents(task_id):
    return [edge["parent_task_id"] for edge in get_chain_parent_edges(task_id)]


def get_chain_parent_edges(task_id):
    conn = get_connection()
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT parent_task_id, branch FROM task_chain_edges WHERE child_task_id = ? ORDER BY parent_task_id",
            (task_id,),
        )]
    finally:
        conn.close()


def release_waiting_chain_task(task_id, task_params, video_info, *, chain_origin):
    conn = get_connection()
    try:
        with conn:
            cursor = conn.execute(
                """UPDATE task_queue
                   SET task_params = ?, video_info = ?, status = 'PENDING', progress = 0,
                       message = '排队等待开始', updated_at = ?
                   WHERE task_id = ? AND status = 'WAITING'
                     AND NOT EXISTS (SELECT 1 FROM task_control
                                     WHERE task_id = ? AND cancel_requested = 1)
                     AND EXISTS (SELECT 1 FROM task_queue WHERE task_id = ? AND updated_at IS ?)""",
                (json.dumps(task_params, ensure_ascii=False), json.dumps(video_info, ensure_ascii=False),
                 datetime.datetime.now(), task_id, task_id, *chain_origin),
            )
            return cursor.rowcount > 0
    finally:
        conn.close()


def list_chain_tasks_to_advance():
    """已结束但下游可能还没推进的链步骤，供 Worker 启动时补一次推进。"""
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute(
        """SELECT * FROM task_queue tq
           WHERE chain_step IS NOT NULL
             AND status IN ('COMPLETED', 'FAILED', 'SKIPPED')
             AND (chain_next_task_id IS NOT NULL OR EXISTS (
                 SELECT 1 FROM task_chain_edges WHERE parent_task_id = tq.task_id
             ))
           ORDER BY chain_step"""
    )
    rows = c.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def count_processing_tasks(exclude_task_id=None):
    conn = get_connection()
    c = conn.cursor()
    safe_exclude = str(exclude_task_id or "").strip()
    if safe_exclude:
        c.execute(
            "SELECT COUNT(1) FROM task_queue WHERE status = 'PROCESSING' AND task_id != ?",
            (safe_exclude,),
        )
    else:
        c.execute("SELECT COUNT(1) FROM task_queue WHERE status = 'PROCESSING'")
    row = c.fetchone()
    conn.close()
    return int((row or [0])[0] or 0)


def request_task_cancel(task_id, reason="已取消（管理员操作）"):
    safe_reason = str(reason or "已取消（管理员操作）").strip() or "已取消（管理员操作）"
    conn = get_connection()
    try:
        with conn:
            now = datetime.datetime.now()
            cursor = conn.execute(
                """UPDATE task_queue SET status = 'FAILED', message = ?, updated_at = ?
                   WHERE task_id = ? AND status IN ('PAUSED', 'WAITING', 'PENDING', 'PROCESSING')""",
                (safe_reason, now, task_id),
            )
            if not cursor.rowcount:
                return False
            conn.execute(
                """INSERT INTO task_control (task_id, cancel_requested, cancel_reason, updated_at)
                   VALUES (?, 1, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET
                     cancel_requested = excluded.cancel_requested,
                     cancel_reason = excluded.cancel_reason,
                     updated_at = excluded.updated_at""",
                (task_id, safe_reason, now),
            )
            return True
    finally:
        conn.close()


def clear_task_cancel_request(task_id):
    conn = get_connection()
    c = conn.cursor()
    c.execute("DELETE FROM task_control WHERE task_id = ?", (task_id,))
    conn.commit()
    conn.close()


def is_task_cancel_requested(task_id):
    conn = get_connection()
    c = conn.cursor()
    c.execute("SELECT cancel_requested FROM task_control WHERE task_id = ?", (task_id,))
    row = c.fetchone()
    conn.close()
    return bool(row and int(row[0] or 0) == 1)
