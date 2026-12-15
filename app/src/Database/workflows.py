"""工作流的草稿、不可变提交记录与独立布局。"""

import datetime
import hashlib
import json
import sqlite3
from contextlib import closing
from uuid import uuid4

from . import core as db

SAVE_TIMEOUT_MS = 250


class WorkflowConflict(ValueError):
    pass


def init_tables(conn):
    if "node_id" not in {row[1] for row in conn.execute("PRAGMA table_info(task_batch_items)")}:
        conn.execute("ALTER TABLE task_batch_items ADD COLUMN node_id TEXT")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_batch_node
                    ON task_batch_items(batch_id, node_id) WHERE node_id IS NOT NULL""")
    conn.execute("""CREATE TABLE IF NOT EXISTS workflow_drafts (
        draft_id TEXT PRIMARY KEY, owner_token TEXT NOT NULL UNIQUE, source_batch_id TEXT,
        graph_json TEXT NOT NULL, content_hash TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS workflow_snapshots (
        batch_id TEXT PRIMARY KEY REFERENCES task_batches(batch_id) ON DELETE CASCADE,
        run_id TEXT NOT NULL UNIQUE, submitted_graph_json TEXT NOT NULL,
        layout_json TEXT NOT NULL, layout_hash TEXT NOT NULL, layout_revision INTEGER NOT NULL DEFAULT 1,
        input_meta_json TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")


def _normalize(value):
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, float) and value == 0:
        return 0
    return value


def canonical_json(value):
    return json.dumps(_normalize(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def get_draft(owner):
    with closing(db.get_connection(SAVE_TIMEOUT_MS)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("""SELECT draft_id, graph_json, source_batch_id, revision, updated_at
                              FROM workflow_drafts WHERE owner_token = ?""", (owner,)).fetchone()
    if not row:
        return None
    draft = dict(row)
    draft["graph"] = json.loads(draft.pop("graph_json"))
    return draft


def save_draft(owner, graph, revision, source_batch_id):
    graph_json = canonical_json(graph)
    digest = _digest(graph_json)
    with closing(db.get_connection(SAVE_TIMEOUT_MS)) as conn, conn:
        conn.row_factory = sqlite3.Row
        # 自动保存的常见路径只读。并发首建由唯一约束裁决，更新由 revision 裁决。
        row = conn.execute("SELECT * FROM workflow_drafts WHERE owner_token = ?", (owner,)).fetchone()
        if row:
            draft_id = row["draft_id"]
            if (row["content_hash"] == digest and row["graph_json"] == graph_json
                    and row["source_batch_id"] == source_batch_id):
                return dict(changed=False, draft_id=draft_id, revision=row["revision"])
            if revision != row["revision"]:
                raise WorkflowConflict("草稿已更新，请重新加载")
            cursor = conn.execute(
                """UPDATE workflow_drafts SET graph_json=?, content_hash=?, source_batch_id=?,
                   revision=revision+1, updated_at=? WHERE draft_id=? AND revision=?""",
                (graph_json, digest, source_batch_id, datetime.datetime.now(), draft_id, revision),
            )
        else:
            if revision is not None:
                raise WorkflowConflict("草稿不存在，请重新加载")
            draft_id = str(uuid4())
            cursor = conn.execute(
                """INSERT INTO workflow_drafts (draft_id, owner_token, source_batch_id, graph_json, content_hash)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(owner_token) DO NOTHING""",
                (draft_id, owner, source_batch_id, graph_json, digest),
            )
        if not cursor.rowcount:
            raise WorkflowConflict("草稿已更新，请重新加载")
        return dict(changed=True, draft_id=draft_id, revision=(revision or 0) + 1)


def prepare_snapshot(graph):
    positions = {node["id"]: node["position"] for node in graph["nodes"] if "position" in node}
    layout = {"positions": graph.get("positions", positions), "viewport": graph.get("viewport", {})}
    layout_json = canonical_json(layout)
    return (canonical_json(graph), layout_json, _digest(layout_json), canonical_json(graph.get("input_meta")))


def insert_snapshot(conn, batch_id, snapshot):
    run_id = str(uuid4())
    conn.execute("""INSERT INTO workflow_snapshots
                    (batch_id, run_id, submitted_graph_json, layout_json, layout_hash, input_meta_json)
                    VALUES (?, ?, ?, ?, ?, ?)""", (batch_id, run_id, *snapshot))
    return run_id


def save_layout(batch_id, run_id, layout, revision):
    layout_json = canonical_json(layout)
    digest = _digest(layout_json)
    with closing(db.get_connection(SAVE_TIMEOUT_MS)) as conn, conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("""SELECT run_id, layout_revision, layout_json, layout_hash
                              FROM workflow_snapshots WHERE batch_id=?""", (batch_id,)).fetchone()
        if not row:
            return None
        if run_id != row["run_id"] or revision != row["layout_revision"]:
            raise WorkflowConflict("工作流或布局版本已变更，请重新加载")
        if row["layout_hash"] == digest and row["layout_json"] == layout_json:
            return dict(changed=False, revision=revision)
        cursor = conn.execute(
            """UPDATE workflow_snapshots SET layout_json=?, layout_hash=?, layout_revision=layout_revision+1,
               updated_at=? WHERE batch_id=? AND run_id=? AND layout_revision=?""",
            (layout_json, digest, datetime.datetime.now(), batch_id, run_id, revision),
        )
        if not cursor.rowcount:
            raise WorkflowConflict("工作流或布局版本已变更，请重新加载")
        return dict(changed=True, revision=revision + 1)


def node_kind(node):
    data = node.get("data")
    return (node.get("kind") or node.get("category")
            or (data.get("kind") if isinstance(data, dict) else None) or node.get("type"))
