import io
import json
import logging
import sqlite3
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from app.src.Api.app_factory import create_app
from app.src.Api.routes import chains
from app.src.Api.services import chain_tasks
from app.src.Config import settings as config
from app.src.Database import admin, core as db
from app.src.Worker import chain, loop
from app.src.Worker.pipelines import dispatch

FAKE_PROBE = {
    "duration": 12.0,
    "fps": 25.0,
    "width": 1920,
    "height": 1080,
    "video_codec": "h264",
    "audio_codec": "aac",
    "has_video": True,
    "has_audio": True,
}


class FakeDb:
    def __init__(self, tasks):
        self.tasks = tasks
        self.params_writes = {}
        self.video_info_writes = {}
        self.status_writes = []

    def get_task(self, task_id):
        task = self.tasks.get(task_id)
        return dict(task) if task else None

    def get_chain_child_edges(self, task_id):
        return []

    def get_chain_parent_edges(self, task_id):
        return []

    def release_waiting_chain_task(self, task_id, params, video_info, *, chain_origin):
        self.params_writes[task_id] = params
        self.video_info_writes[task_id] = video_info
        return self.update_task_status(task_id, "PENDING", expected_status="WAITING")

    def update_task_status(self, task_id, status, progress=None, message=None, *, expected_status=None, chain_origin=None):
        if expected_status is not None and self.tasks[task_id]["status"] != expected_status:
            return False
        self.status_writes.append((task_id, status, message))
        self.tasks[task_id]["status"] = status
        return True


def make_task(task_id, category, status, step, next_id=None, result_path=None):
    return {
        "task_id": task_id,
        "task_category": category,
        "status": status,
        "progress": 100 if status == "COMPLETED" else 0,
        "chain_step": step,
        "chain_next_task_id": next_id,
        "result_path": result_path,
        "task_params": "{}",
    }


class ChainAdvanceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        probe = patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE))
        probe.start()
        self.addCleanup(probe.stop)
        event = patch.object(chain, "send_event")
        self.send_event = event.start()
        self.addCleanup(event.stop)

    def _make_result(self, name="out.mp4"):
        path = self.tmp_dir / name
        path.write_bytes(b"0" * 2048)
        return path

    def test_completed_step_releases_next_step(self):
        result = self._make_result()
        fake = FakeDb(
            {
                "0001": make_task("0001", "convert", "COMPLETED", 0, "0002", str(result)),
                "0002": make_task("0002", "transcribe", "WAITING", 1),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.tasks["0002"]["status"], "PENDING")
        media_files = fake.params_writes["0002"]["media_files"]
        self.assertEqual(media_files[0]["upload_path"], str(result))
        self.assertEqual(fake.video_info_writes["0002"]["media_count"], 1)

    def test_enhance_step_gets_upscaler_fields(self):
        result = self._make_result("clip.mkv")
        fake = FakeDb(
            {
                "0001": make_task("0001", "convert", "COMPLETED", 0, "0002", str(result)),
                "0002": make_task("0002", "enhance", "WAITING", 1),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        params = fake.params_writes["0002"]
        self.assertEqual(params["upload_path"], str(result))
        self.assertEqual(params["filename"], "clip.mkv")
        self.assertEqual(params["input_type"], "Video")
        self.assertEqual(params["source_video_codec"], "h264")

    def test_zip_result_fails_next_step_instead_of_guessing(self):
        result = self._make_result("batch.zip")
        fake = FakeDb(
            {
                "0001": make_task("0001", "convert", "COMPLETED", 0, "0002", str(result)),
                "0002": make_task("0002", "enhance", "WAITING", 1),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.tasks["0002"]["status"], "FAILED")
        self.assertIn("压缩包", fake.status_writes[0][2])

    def test_subtitle_result_is_rejected_by_video_step(self):
        result = self._make_result("sub.srt")
        fake = FakeDb(
            {
                "0001": make_task("0001", "transcribe", "COMPLETED", 0, "0002", str(result)),
                "0002": make_task("0002", "enhance", "WAITING", 1),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.tasks["0002"]["status"], "FAILED")

    def test_failed_step_fails_every_waiting_step_downstream(self):
        fake = FakeDb(
            {
                "0001": make_task("0001", "convert", "FAILED", 0, "0002"),
                "0002": make_task("0002", "enhance", "WAITING", 1, "0003"),
                "0003": make_task("0003", "transcribe", "WAITING", 2),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.tasks["0002"]["status"], "FAILED")
        self.assertEqual(fake.tasks["0003"]["status"], "FAILED")
        self.assertEqual(self.send_event.call_count, 2)

    def test_advance_is_idempotent_for_already_released_step(self):
        result = self._make_result()
        fake = FakeDb(
            {
                "0001": make_task("0001", "convert", "COMPLETED", 0, "0002", str(result)),
                "0002": make_task("0002", "enhance", "PROCESSING", 1),
            }
        )
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.tasks["0002"]["status"], "PROCESSING")
        self.assertEqual(fake.params_writes, {})

    def test_failed_middle_step_does_not_block_failure_propagation(self):
        fake = FakeDb({
            "0001": make_task("0001", "convert", "FAILED", 0, "0002"),
            "0002": make_task("0002", "enhance", "FAILED", 1, "0003"),
            "0003": make_task("0003", "transcribe", "WAITING", 2),
        })
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")
        self.assertEqual(fake.tasks["0003"]["status"], "FAILED")

    def test_completed_step_propagates_cancelled_next_step(self):
        fake = FakeDb({
            "0001": make_task("0001", "convert", "COMPLETED", 0, "0002"),
            "0002": make_task("0002", "enhance", "FAILED", 1, "0003"),
            "0003": make_task("0003", "transcribe", "WAITING", 2),
        })
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")
        self.assertEqual(fake.tasks["0003"]["status"], "FAILED")

    def test_plain_task_is_untouched(self):
        fake = FakeDb({"0001": make_task("0001", "enhance", "COMPLETED", None)})
        with patch.object(chain, "db", fake):
            chain.advance_chain("0001")

        self.assertEqual(fake.status_writes, [])


class ChainValidationTests(unittest.TestCase):
    def test_transcribe_must_be_last(self):
        steps = [{"category": "transcribe"}, {"category": "enhance"}]
        self.assertIn("最后一步", chain_tasks._validate_steps(steps))

    def test_multi_output_convert_mode_cannot_be_intermediate(self):
        steps = [
            {"category": "convert", "params": {"convert_mode": "export_frames"}},
            {"category": "enhance"},
        ]
        with patch.object(config, "TRANSCRIPTION_LITE", False):
            self.assertIn("多个文件", chain_tasks._validate_steps(steps))

    def test_multi_output_convert_mode_is_fine_as_last_step(self):
        steps = [
            {"category": "enhance"},
            {"category": "convert", "params": {"convert_mode": "export_frames"}},
        ]
        with patch.object(config, "TRANSCRIPTION_LITE", False):
            self.assertIsNone(chain_tasks._validate_steps(steps))

    def test_step_count_is_capped(self):
        steps = [{"category": "enhance"}] * (chain_tasks.CHAIN_MAX_STEPS + 1)
        self.assertIn("最多", chain_tasks._validate_steps(steps))

    def test_unknown_category_is_rejected(self):
        self.assertIn("不支持", chain_tasks._validate_steps([{"category": "download"}]))

    def test_empty_steps_rejected(self):
        self.assertIn("不能为空", chain_tasks._validate_steps([]))

    def test_composite_params_survive_form_parser(self):
        form = chain_tasks._as_form({"watermark_timeline": [{"text": "hi"}], "crf": 20, "fp16": True})
        self.assertEqual(form["watermark_timeline"], '[{"text": "hi"}]')
        self.assertEqual(form["crf"], 20)
        self.assertIs(form["fp16"], True)


class ChainDatabaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db_path = patch.object(db, "DB_PATH", self.root / "tasks.db")
        db_path.start()
        self.addCleanup(db_path.stop)
        db.init_db()
        events = patch.object(chain, "send_event")
        events.start()
        self.addCleanup(events.stop)

    def _create_chain(self):
        source = self.root / "source.mp4"
        source.write_bytes(b"video")
        saved = [{"upload_path": str(source)}]
        with patch.object(config, "TRANSCRIPTION_LITE", False), \
                patch.object(chain_tasks, "save_uploaded_files", return_value=(saved, None)), \
                patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            return chain_tasks.create_chain(
                object(), [{"category": "convert"}, {"category": "convert"}],
                "127.0.0.1", self.root / "output", self.root / "upload", logging.getLogger("test"),
            )

    def _post_dag(self, links, categories=None, node_options=None, probe=None, canvas=None):
        categories = categories or {}
        node_options = node_options or {}
        probe = dict(FAKE_PROBE if probe is None else probe)
        node_ids = dict.fromkeys(edge[1] for edge in links)
        graph = {
            "nodes": [
                {"id": node_id, "category": categories.get(node_id, "convert"), **node_options.get(node_id, {})}
                for node_id in node_ids
            ],
            "edges": [dict(zip(("source", "target", "branch"), edge)) for edge in links],
        }
        with (
            patch.object(config, "TRANSCRIPTION_LITE", False),
            patch.multiple(chains, OUTPUT_ROOT=self.root / "output", UPLOAD_ROOT=self.root / "upload"),
            patch("app.src.Api.services.uploads.ffprobe_info", return_value=probe),
            patch("app.src.Utils.media_items.ffprobe_info", return_value=probe),
        ):
            return create_app().test_client().post("/api/chains", data={
                "file": (io.BytesIO(b"source"), "source.mp4"),
                "graph": json.dumps(graph),
                **({"canvas_snapshot": json.dumps(canvas)} if canvas is not None else {}),
            })

    def test_two_disjoint_batch_pools_and_single_occupancy_query(self):
        self.assertEqual(db.NORMAL_BATCH_RANGE, range(9500, 9950))
        self.assertEqual(db.WORKFLOW_BATCH_RANGE, range(9950, 9991))
        with closing(db.get_connection()) as conn, conn:
            self.assertEqual(db.create_batch("enhance", conn), "9500")
            conn.executemany("INSERT INTO task_batches (batch_id) VALUES (?)",
                             [(str(i),) for i in range(9501, 9949)])
            self.assertEqual(db.create_batch("transcribe", conn), "9949")
            with self.assertRaises(db.BatchIdPoolExhausted) as exhausted:
                db.create_batch("enhance", conn)
            self.assertEqual(exhausted.exception.capacity, 450)
            db.create_task("9950", "127.0.0.1", {}, {}, connection=conn)
            conn.execute("INSERT INTO task_batches (batch_id) VALUES ('9951')")
            queries = []
            conn.set_trace_callback(queries.append)
            self.assertEqual(db.new_batch_id("chain", conn), "9952")
            self.assertEqual(len(queries), 1)
            self.assertIn("UNION", queries[0])
            self.assertEqual(queries[0].count("BETWEEN"), 2)
        self.assertEqual(db.get_workflow_pool_status(), {
            "capacity": 41, "used": 2, "available": 39, "range_start": 9950, "range_end": 9990,
        })

    def test_concurrent_batch_allocations_cannot_collide(self):
        with ThreadPoolExecutor(max_workers=6) as workers:
            ids = list(workers.map(db.create_batch, ["chain"] * 12))
        self.assertEqual(sorted(ids), [str(i) for i in range(9950, 9962)])

    def test_full_workflow_pool_cleanup_and_reused_id_rejects_stale_writes(self):
        client = create_app().test_client()
        self.assertEqual(client.get("/api/chains/pool-status").json["available"], 41)
        for index in range(41):
            response = self._post_dag([("input", "a")])
            self.assertEqual(response.status_code, 201, response.json)
            self.assertEqual(response.json["chain_id"], str(9950 + index))
            if not index:
                first = response.json
        self.assertEqual(client.get("/api/chains/pool-status").json["available"], 0)
        def directories():
            return {path for root in ("output", "upload") for path in (self.root / root).iterdir()}
        before = directories()
        rejected = self._post_dag([("input", "a"), ("a", "b")])
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json, {
            "error_code": "workflow_id_pool_exhausted",
            "error": "工作流编号已满（41/41），请前往管理中心删除不再需要的工作流后重试。",
            "capacity": 41, "available": 0, "range_start": 9950, "range_end": 9990,
        })
        self.assertEqual(before, directories())
        old_id = first["task_ids"][0]
        db.update_task_status(old_id, "FAILED")
        url = "/api/admin/batches/9950"
        with patch.object(db, "TASK_ROOTS", (self.root / "upload", self.root / "output")):
            deleted = client.delete(url, json={"run_id": first["run_id"]})
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(len(before - directories()), 2)
        self.assertEqual(client.get("/api/chains/9950/canvas").status_code, 404)
        second = self._post_dag([("input", "a")]).json
        self.assertEqual(second["chain_id"], "9950")
        self.assertNotEqual(second["run_id"], first["run_id"])
        layout = client.get("/api/chains/9950/canvas").json["layout"]
        stale = {"layout": layout, "run_id": first["run_id"], "revision": 1}
        self.assertEqual(client.put("/api/chains/9950/layout", json=stale).status_code, 409)
        db.update_task_status(second["task_ids"][0], "FAILED")
        self.assertEqual(client.delete(url, query_string={"run_id": first["run_id"]}).status_code, 409)
        self.assertEqual(client.get("/api/chains/9950/canvas").json["run_id"], second["run_id"])

    def test_draft_owner_precision_no_update_and_conflict(self):
        app = create_app()
        client = app.test_client()
        url = "/api/workflow-drafts/current"
        initial = client.get(url)
        self.assertEqual(initial.json, {"draft": None})
        for flag in ("bv_draft_owner=", "HttpOnly", "SameSite=Lax"):
            self.assertIn(flag, initial.headers["Set-Cookie"])
        graph = {"nodes": [{"id": "a", "position": {"x": 123.45678901234567, "y": -0.0}}],
                 "viewport": {"zoom": 0.123456789}, "edges": []}
        body = {"graph": graph, "revision": None, "source_batch_id": "9950"}
        created = client.put(url, json=body).json
        self.assertTrue(created["changed"])
        self.assertEqual(created["revision"], 1)
        self.assertIsNone(app.test_client().get(url).json["draft"])
        stored = client.get(url).json["draft"]
        self.assertEqual(stored["graph"], graph)
        self.assertEqual(stored["source_batch_id"], "9950")
        self.assertNotIn("owner_token", stored)
        with closing(db.get_connection()) as conn, conn:
            conn.execute("""CREATE TRIGGER no_draft_update BEFORE UPDATE ON workflow_drafts
                            BEGIN SELECT RAISE(ABORT, 'unexpected update'); END""")
        graph["nodes"][0]["position"]["y"] = 0
        body["graph"] = dict(reversed(list(graph.items())))
        same = client.put(url, data=json.dumps(body), content_type="application/json")
        self.assertEqual(same.json, {**created, "changed": False})
        with closing(db.get_connection()) as conn, conn:
            conn.execute("DROP TRIGGER no_draft_update")
        graph["viewport"]["zoom"] += 1e-12
        self.assertEqual(client.put(url, json=body).status_code, 409)
        body["revision"] = 1
        self.assertEqual(client.put(url, json=body).json, {**created, "revision": 2})
        body["source_batch_id"] = None
        self.assertEqual(client.put(url, json=body).status_code, 409)
        self.assertEqual(db.get_workflow_pool_status()["used"], 0)

    def test_canvas_snapshot_and_optimistic_layout_are_independent(self):
        client = create_app().test_client()
        position = {"x": 123.45678901234567, "y": -2.3456789123}
        canvas = {"nodes": [{"id": "in", "kind": "input"}, {"id": "a", "kind": "convert",
                            "params": {"quality": 1}, "position": position}, {"id": "o", "kind": "output"}],
                  "edges": [{"source": "in", "target": "a"}, {"source": "a", "target": "o"}],
                  "viewport": {"x": -0.0, "y": 8.123456789, "zoom": 0.8123456789},
                  "input_meta": {"name": "样本.mp4"}}
        result = self._post_dag([("input", "a")], canvas=canvas).json
        url = f"/api/chains/{result['chain_id']}"
        current = client.get(url + "/canvas").json
        self.assertEqual(current["submitted_graph"], canvas)
        self.assertEqual(current["node_task_map"], result["node_task_map"])
        self.assertEqual(current["run_id"], result["run_id"])
        self.assertEqual(current["input_meta"], canvas["input_meta"])
        self.assertEqual(current["layout"], {"positions": {"a": position}, "viewport": canvas["viewport"]})
        self.assertEqual(current["layout_revision"], 1)
        body = {"layout": current["layout"], "revision": 1, "run_id": current["run_id"]}
        with closing(db.get_connection()) as conn, conn:
            original = conn.execute("SELECT submitted_graph_json FROM workflow_snapshots").fetchone()[0]
            conn.execute("""CREATE TRIGGER no_layout_update BEFORE UPDATE ON workflow_snapshots
                            BEGIN SELECT RAISE(ABORT, 'unexpected update'); END""")
        self.assertEqual(client.put(url + "/layout", json=body).json, {"changed": False, "revision": 1})
        with closing(db.get_connection()) as conn, conn:
            conn.execute("DROP TRIGGER no_layout_update")
        body["layout"]["positions"]["a"]["x"] += 1e-10
        self.assertEqual(client.put(url + "/layout", json=body).json, {"changed": True, "revision": 2})
        self.assertEqual(client.put(url + "/layout", json=body).status_code, 409)
        updated = client.get(url + "/canvas").json
        self.assertEqual(updated["layout"], body["layout"])
        self.assertEqual(updated["submitted_graph"], canvas)
        with closing(db.get_connection()) as conn:
            self.assertEqual(conn.execute("SELECT submitted_graph_json FROM workflow_snapshots").fetchone()[0],
                             original)

    def test_node_progress_from_worker_and_live_event(self):
        from app.src.Worker.pipelines.conversion import progress
        app = create_app()
        client = app.test_client()
        created = self._post_dag([("input", "a"), ("a", "b")], node_options={"a": {"max_retries": 2}}).json
        batch_id = created["chain_id"]
        a, b = created["task_ids"]
        self.assertEqual(db.get_task(a)["message"], "排队等待开始")
        self.assertEqual(db.get_task(b)["message"], "等待上游节点")
        db.update_task_status(a, "FAILED")
        self.assertTrue(db.requeue_task_for_retry(a, "重试"))
        with patch.object(progress, "send_event") as event, patch.object(progress, "get_gpu_utilization", return_value=0):
            progress.emit_progress(a, 30, "编码", stage="encode", unit_done=3, unit_total=10, unit_label="秒")
        status = client.get(f"/api/batches/{batch_id}").json
        self.assertEqual(status["run_id"], created["run_id"])
        first, second = status["children"]
        for key, value in dict(node_id="a", task_id=a, stage="encode", unit_done=3, unit_total=10,
                               unit_label="秒", retry_count=1, max_retries=2, condition_result=None,
                               result_available=False).items():
            self.assertEqual(first[key], value)
        self.assertEqual(second["node_id"], "b")
        app.extensions["socketio"] = socket = Mock()
        with patch.object(config, "EVENTS_SHARED_TOKEN", "test"):
            response = client.post("/api/events", headers={"X-Event-Token": "test"},
                                   json={**event.call_args.args[0], "unit_done": 4, "progress": 40})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(socket.emit.call_args.kwargs["to"], batch_id)
        frame = socket.emit.call_args.args[1]
        self.assertEqual(frame["run_id"], created["run_id"])
        self.assertEqual(frame["children"][0]["unit_done"], 4)
        self.assertEqual(frame["children"][1], second)
        self.assertEqual(frame["progress"], 20)

    def test_outputs_only_use_connected_completed_files_even_after_failure(self):
        canvas = {
            "nodes": [{"id": "input", "kind": "input"}]
                     + [{"id": key, "kind": "convert"} for key in ("a", "b", "fallback")]
                     + [{"id": key, "kind": "output"} for key in ("one", "both", "empty")],
            "edges": [{"source": "input", "target": "a"}, {"source": "input", "target": "b"},
                      {"source": "a", "target": "fallback", "sourceHandle": "error"},
                      {"source": "a", "target": "one"}, {"source": "fallback", "target": "one"},
                      {"source": "fallback", "target": "both"}, {"source": "b", "target": "both"},
                      {"source": "a", "target": "empty"}],
        }
        created = self._post_dag([("input", "a"), ("input", "b"), ("a", "fallback", "error")],
                                 canvas=canvas).json
        ids = created["node_task_map"]
        db.update_task_status(ids["a"], "FAILED")
        with patch("app.src.Utils.media_items.ffprobe_info", return_value=FAKE_PROBE):
            chain.advance_chain(ids["a"])
        self.assertEqual(db.get_task(ids["fallback"])["status"], "PENDING")
        for key in ("a", "b", "fallback"):
            path = self.root / key / "same.mp4"
            path.parent.mkdir()
            path.write_bytes(key.encode())
            db.update_task_result(ids[key], path)
            if key != "a":
                db.update_task_status(ids[key], "COMPLETED", 100)
        client = create_app().test_client()
        url = f"/api/chains/{created['chain_id']}"
        status = client.get(url + "/canvas").json
        self.assertEqual(status["status"], "FAILED")
        summary = {node["node_id"]: node for node in status["output_nodes"]}
        self.assertEqual(summary["one"]["task_ids"], [ids["fallback"]])
        self.assertEqual(summary["both"]["result_count"], 2)
        self.assertFalse(summary["empty"]["result_available"])
        self.assertEqual(client.get(url + "/outputs/empty/result").status_code, 400)
        self.assertEqual(client.get(url + "/outputs/a/result").status_code, 404)
        with client.get(url + "/outputs/one/result") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"fallback")
        with client.get(url + "/outputs/both/result") as response:
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual(len(archive.namelist()), 2)
                self.assertEqual({archive.read(name) for name in archive.namelist()}, {b"b", b"fallback"})
        path.unlink()
        self.assertEqual(client.get(url + "/outputs/one/result").status_code, 400)

    def test_delete_workflow_rolls_back_and_cleans_only_after_commit(self):
        created = self._post_dag([("input", "a"), ("a", "b")]).json
        batch_id = created["chain_id"]
        a, b = created["task_ids"]
        client = create_app().test_client()
        with self.assertRaisesRegex(ValueError, "排队中"):
            admin.delete_batch(batch_id)
        admin.cancel_batch(batch_id)
        response = client.delete(f"/api/admin/tasks/{a}")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["error"], "工作流子任务不可单独删除，请删除整个工作流")
        db.create_task("9000", "127.0.0.1", {}, {})
        with closing(db.get_connection()) as conn, conn:
            conn.execute("""CREATE TRIGGER abort_delete BEFORE DELETE ON task_batches
                            BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
        with patch.object(db, "cleanup_task_files") as cleanup:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "rollback"):
                admin.delete_batch(batch_id)
            cleanup.assert_not_called()
        self.assertEqual(db.get_chain_children(a), [b])
        self.assertEqual(client.get(f"/api/chains/{batch_id}/canvas").json["run_id"], created["run_id"])
        with closing(db.get_connection()) as conn, conn:
            conn.execute("DROP TRIGGER abort_delete")

        def reuse_during_cleanup(tasks):
            self.assertEqual({item["task_id"] for item in tasks}, {a, b})
            with closing(db.get_connection()) as conn:
                for table in ("task_chain_edges", "task_batch_items", "workflow_snapshots", "task_batches",
                              "task_control"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT task_id FROM task_queue").fetchall(), [("9000",)])
            self.assertEqual(db.create_batch("chain"), batch_id)

        with patch.object(db, "cleanup_task_files", side_effect=reuse_during_cleanup) as cleanup:
            admin.delete_batch(batch_id, run_id=created["run_id"])
            cleanup.assert_called_once()
        self.assertIsNotNone(db.get_batch(batch_id))

    def test_legacy_chain_and_ordinary_task_survive_migration(self):
        db.create_task("0001", "127.0.0.1", {"filename": "old"}, {})
        db.create_task("0002", "127.0.0.1", {}, {}, status="COMPLETED")
        with closing(db.get_connection()) as conn, conn:
            conn.executescript("""
                DROP TABLE task_batch_items;
                CREATE TABLE task_batch_items (batch_id TEXT, task_id TEXT, task_category TEXT,
                    item_label TEXT, created_at DATETIME, PRIMARY KEY (batch_id,task_id));
                INSERT INTO task_batches (batch_id, batch_category) VALUES ('9501', 'chain');
                INSERT INTO task_batch_items (batch_id,task_id,task_category) VALUES ('9501','0002','enhance');
            """)
        db.init_db()
        db.init_db()
        legacy = create_app().test_client().get("/api/chains/9501/canvas").json
        self.assertTrue(legacy["legacy"])
        self.assertIsNone(legacy["submitted_graph"])
        self.assertEqual(legacy["children"][0]["task_id"], "0002")
        self.assertEqual(json.loads(db.get_task("0001")["task_params"]), {"filename": "old"})

    def _complete_parent(self, task_id):
        result = self.root / "result.mp4"
        result.write_bytes(b"result")
        db.update_task_result(task_id, result)
        db.update_task_status(task_id, "COMPLETED", progress=100)
        return result

    def test_retry_actions_track_files_and_active_tasks(self):
        created = self._post_dag([("input", "a"), ("a", "b")]).json
        a, b = created["task_ids"]
        url = f"/api/chains/{created['chain_id']}"
        client = create_app().test_client()
        intermediate = self._complete_parent(a)
        db.update_task_status(b, "FAILED")
        actions = lambda: client.get(url + "/canvas").json["run_actions"]

        self.assertTrue(actions()["retry_failed"]["available"])
        self.assertEqual(actions()["retry_failed"]["reuse_node_ids"], ["a"])
        self.assertEqual(actions()["retry_failed"]["retry_node_ids"], ["b"])
        self.assertTrue(actions()["rerun"]["available"])
        intermediate.unlink()
        self.assertFalse(actions()["retry_failed"]["available"])
        self.assertTrue(actions()["rerun"]["available"])
        self.assertEqual(client.post(url + "/retry", json={"mode": "retry_failed"}).status_code, 409)
        self.assertEqual(db.get_task(b)["status"], "FAILED")
        Path(json.loads(db.get_task(a)["video_info"])["upload_path"]).unlink()
        self.assertEqual(actions()["rerun"]["reason_code"], "missing_input")
        self.assertEqual(client.post(url + "/retry", json={"mode": "rerun"}).status_code, 409)

        for status in ("PENDING", "PROCESSING", "PAUSED"):
            with self.subTest(status=status):
                db.update_task_status(a, status)
                self.assertEqual(actions()["retry_failed"]["reason_code"], "active")
                self.assertFalse(actions()["rerun"]["available"])
                self.assertEqual(client.post(url + "/retry", json={"mode": "rerun"}).status_code, 409)

    def test_retry_failed_rebinds_input_and_resets_error_branch(self):
        created = self._post_dag([("input", "a"), ("a", "b"), ("b", "c"), ("b", "d", "error")]).json
        ids = created["node_task_map"]
        app = create_app()
        socketio = Mock()
        app.extensions["socketio"] = socketio
        client = app.test_client()
        url = f"/api/chains/{created['chain_id']}"
        result = self._complete_parent(ids["a"])
        before = db.get_task(ids["a"])
        db.update_task_status(ids["b"], "FAILED", 35, stage="process", unit_done=3, unit_total=9)
        db.update_task_status(ids["c"], "SKIPPED", 100)
        db.update_task_status(ids["d"], "COMPLETED", 100, result_path=self.root / "old.mp4")
        db.upsert_task_progress(ids["d"], 100, 1)
        db.upsert_segment(ids["d"], "old", 1, 1, 100, 100)
        with closing(db.get_connection()) as conn, conn:
            conn.execute("UPDATE task_queue SET retry_count=2 WHERE task_id=?", (ids["b"],))

        before_canvas = client.get(url + "/canvas").json
        action = before_canvas["run_actions"]["retry_failed"]
        self.assertCountEqual(action["retry_node_ids"], ["b", "c", "d"])
        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            response = client.post(url + "/retry", json={"mode": "retry_failed", "run_id": created["run_id"]})
        self.assertEqual(response.status_code, 200, response.json)
        socketio.emit.assert_called_once_with("frame", response.json, to=created["chain_id"])
        self.assertEqual(db.get_task(ids["a"]), before)
        self.assertEqual(json.loads(db.get_task(ids["b"])["video_info"])["upload_path"], str(result))
        self.assertEqual(json.loads(db.get_task(ids["b"])["task_params"])["video_files"][0]["upload_path"], str(result))
        for key, status in (("b", "PENDING"), ("c", "WAITING"), ("d", "WAITING")):
            task = db.get_task(ids[key])
            self.assertEqual(task["status"], status)
            self.assertEqual([task[field] for field in ("progress", "retry_count", "unit_done", "unit_total")],
                             [0, 0, 0, 0])
            self.assertIsNone(task["result_path"])
        self.assertIsNone(db.get_task_progress(ids["d"]))
        self.assertIsNone(db.get_segment_progress(ids["d"], "old"))
        after_canvas = client.get(url + "/canvas").json
        for key in ("run_id", "layout", "layout_revision", "submitted_graph"):
            self.assertEqual(before_canvas[key], after_canvas[key])

    def test_rerun_resets_all_roots_and_rejects_concurrent_request(self):
        created = self._post_dag([("input", "a"), ("input", "b"), ("a", "c"), ("b", "c")],
                                 {"c": "gate"}).json
        ids = created["node_task_map"]
        app = create_app()
        client = app.test_client()
        url = f"/api/chains/{created['chain_id']}"
        self._complete_parent(ids["a"])
        self._complete_parent(ids["b"])
        db.update_task_status(ids["c"], "FAILED", 80)
        self.assertEqual(client.get(url + "/canvas").json["run_actions"]["retry_failed"]["reason_code"], "ambiguous")
        self.assertEqual(client.post(url + "/retry", json={"mode": "rerun", "run_id": "previous"}).status_code, 409)
        self.assertEqual(client.post(url + "/retry", json={"mode": []}).status_code, 400)
        self.assertEqual(client.post("/api/chains/9990/retry", json={"mode": "rerun"}).status_code, 404)

        def retry(_):
            return app.test_client().post(url + "/retry", json={"mode": "rerun"}).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(retry, range(2)), [200, 409])
        for key, status in (("a", "PENDING"), ("b", "PENDING"), ("c", "WAITING")):
            task = db.get_task(ids[key])
            self.assertEqual(task["status"], status)
            self.assertEqual(task["progress"], 0)
            self.assertIsNone(task["result_path"])

    def test_stale_worker_completion_cannot_release_reset_child(self):
        created = self._post_dag([("input", "a"), ("a", "b")]).json
        a, b = created["task_ids"]
        self._complete_parent(a)
        old_parent = db.get_task(a)
        db.update_task_status(b, "FAILED")
        url = f"/api/chains/{created['chain_id']}/retry"
        self.assertEqual(create_app().test_client().post(url, json={"mode": "rerun"}).status_code, 200)

        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            chain._advance_task(old_parent)
            self.assertEqual(db.get_task(b)["status"], "WAITING")
            self._complete_parent(a)
            chain.advance_chain(a)
        self.assertEqual(db.get_task(b)["status"], "PENDING")

    def test_dag_fans_out_from_input_and_processing_node(self):
        response = self._post_dag([("input", "a"), ("input", "b"), ("a", "c"), ("a", "d")])
        self.assertEqual(response.status_code, 201, response.json)
        a, b, c, d = response.json["task_ids"]
        self.assertEqual(response.json["node_task_map"], dict(zip("abcd", (a, b, c, d))))
        self.assertEqual([db.get_task(i)["status"] for i in (a, b, c, d)],
                         ["PENDING", "PENDING", "WAITING", "WAITING"])
        self.assertEqual([row["task_id"] for row in db.list_batch_items(response.json["chain_id"])], [a, b, c, d])
        self.assertEqual(db.get_chain_children(a), [c, d])
        self.assertEqual(db.get_chain_parents(d), [a])
        self.assertIsNone(db.get_task(a)["chain_next_task_id"])

        source_a, source_b = [
            Path(json.loads(db.get_task(i)["video_info"])["upload_path"]) for i in (a, b)
        ]
        self.assertNotEqual(source_a, source_b)
        self.assertTrue(source_a.samefile(source_b))
        source_a.unlink()
        self.assertEqual(source_b.read_bytes(), b"source")

        result = self._complete_parent(a)
        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            chain.recover_chains()
            chain.advance_chain(a)
        for task_id in (c, d):
            task = db.get_task(task_id)
            self.assertEqual(task["status"], "PENDING")
            self.assertEqual(json.loads(task["task_params"])["video_files"][0]["upload_path"], str(result))

    def test_failed_dag_branch_propagates_without_affecting_sibling(self):
        response = self._post_dag([("input", "a"), ("a", "b"), ("a", "c"), ("b", "d"), ("c", "e")])
        self.assertEqual(response.status_code, 201, response.json)
        a, b, c, d, e = response.json["task_ids"]
        self._complete_parent(a)
        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            chain.advance_chain(a)
        db.update_task_status(b, "FAILED")
        chain.advance_chain(b)
        self.assertEqual([db.get_task(i)["status"] for i in (b, c, d, e)],
                         ["FAILED", "PENDING", "FAILED", "WAITING"])

    def test_condition_selects_branch_and_skips_entire_other_branch(self):
        links = [
            ("input", "condition"), ("condition", "yes", "true"), ("condition", "no", "false"),
            ("yes", "after_yes"), ("no", "after_no"),
        ]
        for field, operator, value, probe, selected in (
            ("height", "lt", 1080, dict(FAKE_PROBE, height=720), "yes"),
            ("height", "lt", 1080, FAKE_PROBE, "no"),
            ("has_audio", "eq", True, FAKE_PROBE, "yes"),
            ("has_audio", "eq", True, dict(FAKE_PROBE, has_audio=False), "no"),
            ("file_size_mb", "gte", 0, FAKE_PROBE, "yes"),
            ("detected_language", "eq", "zh", dict(FAKE_PROBE, detected_language="zh"), "yes"),
        ):
            with self.subTest(field=field, selected=selected):
                response = self._post_dag(
                    links, {"condition": "condition"},
                    {"condition": {"params": {"field": field, "operator": operator, "value": value}}}, probe,
                )
                self.assertEqual(response.status_code, 201, response.json)
                ids = response.json["node_task_map"]
                task_id = ids["condition"]
                task = db.get_task(task_id)
                source = json.loads(task["task_params"])["upload_path"]
                self.assertEqual(db.get_chain_child_edges(task_id), [
                    {"child_task_id": ids["yes"], "branch": "true"},
                    {"child_task_id": ids["no"], "branch": "false"},
                ])
                with patch.object(dispatch, "send_event") as event, patch.object(
                    loop, "_run_task_process"
                ) as subprocess_run, patch("app.src.Utils.media_items.ffprobe_info", return_value=probe) as probe_run:
                    loop._run_queued_task(db.get_next_task_atomic())
                    subprocess_run.assert_not_called()
                    # 只有释放下游节点时探测输入，条件节点直接使用已存的元数据。
                    probe_run.assert_called_once_with(Path(source))
                    self.assertEqual(event.call_args.args[0]["status"], "COMPLETED")

                current = db.get_task(task_id)
                self.assertEqual(current["status"], "COMPLETED")
                self.assertEqual(current["result_path"], source)
                self.assertIs(json.loads(current["video_info"])["condition_result"], selected == "yes")
                skipped = "no" if selected == "yes" else "yes"
                self.assertEqual(db.get_task(ids[skipped])["status"], "SKIPPED")
                self.assertEqual(db.get_task(ids[f"after_{skipped}"])["status"], "SKIPPED")
                self.assertEqual(db.get_task(ids[selected])["status"], "PENDING")
                self.assertEqual(db.get_task(ids[f"after_{selected}"])["status"], "WAITING")
                for name in (selected, f"after_{selected}"):
                    self._complete_parent(ids[name])
                client = create_app().test_client()
                batch = client.get(f"/api/batches/{response.json['chain_id']}").json
                self.assertEqual((batch["status"], batch["progress"]), ("COMPLETED", 100))
                condition = batch["children"][0]
                self.assertIs(condition["condition_result"], selected == "yes")
                self.assertFalse(condition["result_available"])
                self.assertEqual(condition["message"], "条件判断结果：" + ("成立" if selected == "yes" else "不成立"))
                archive = client.get(f"/api/batches/{response.json['chain_id']}/result")
                self.assertEqual(archive.status_code, 200)
                with zipfile.ZipFile(io.BytesIO(archive.data)) as result_zip:
                    result_ids = {name.split("_", 1)[0] for name in result_zip.namelist() if name != "manifest.json"}
                    self.assertEqual(result_ids, {ids[name] for name in (selected, f"after_{selected}")})
                archive.close()

    def test_invalid_condition_config_and_branch_labels_are_rejected(self):
        for params, branch, error in (
            ({"field": "__class__", "operator": "eq", "value": 1}, "true", "field"),
            ({"field": "height", "operator": "eval", "value": 1}, "true", "operator"),
            ({"field": "height", "operator": "eq"}, "true", "value"),
            ({"field": "height", "operator": "eq", "value": 1}, None, "branch"),
            ({"field": "height", "operator": "eq", "value": 1}, "error", "branch"),
        ):
            with self.subTest(params=params, branch=branch):
                response = self._post_dag(
                    [("input", "a"), ("a", "b", branch)], {"a": "condition"}, {"a": {"params": params}},
                )
                self.assertEqual(response.status_code, 400, response.json)
                self.assertIn(error, response.json["error"])
        response = self._post_dag([("input", "a"), ("a", "b", "true")])
        self.assertEqual(response.status_code, 400, response.json)

    def test_gate_stays_paused_through_recovery_until_resumed(self):
        response = self._post_dag(
            [("input", "a"), ("a", "b")], {"a": "gate"}, {"a": {"params": {"note": "检查输入"}}},
        )
        self.assertEqual(response.status_code, 201, response.json)
        a, b = response.json["task_ids"]
        client = create_app().test_client()
        self.assertEqual(client.post("/api/tasks/missing/resume").status_code, 404)
        self.assertEqual(client.post(f"/api/tasks/{a}/resume").status_code, 400)
        with patch.object(dispatch, "send_event") as event:
            loop._run_queued_task(db.get_next_task_atomic())
            self.assertEqual(event.call_args.args[0]["status"], "PAUSED")

        loop.recover_tasks()
        chain.recover_chains()
        gate = db.get_task(a)
        self.assertEqual(gate["status"], "PAUSED")
        self.assertIn("检查输入", gate["message"])
        self.assertEqual(db.get_task(b)["status"], "WAITING")
        self.assertNotIn(a, {task["task_id"] for task in db.get_unfinished_tasks()})
        batch_id = response.json["chain_id"]
        self.assertEqual(client.get(f"/api/batches/{batch_id}").json["status"], "PAUSED")
        self.assertEqual(admin.list_batches(status="PAUSED")[0]["batch_id"], batch_id)

        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            resumed = client.post(f"/api/tasks/{a}/resume")
        self.assertEqual(resumed.status_code, 200, resumed.json)
        self.assertEqual(resumed.json, {"ok": True, "task_id": a, "status": "COMPLETED"})
        self.assertEqual(db.get_task(a)["message"], "已人工放行")
        child = db.get_task(b)
        self.assertEqual(child["status"], "PENDING")
        self.assertEqual(json.loads(child["task_params"])["video_files"][0]["upload_path"], gate["result_path"])
        self.assertEqual(client.post(f"/api/tasks/{a}/resume").status_code, 400)

    def test_cancel_paused_gate_does_not_release_error_branch(self):
        response = self._post_dag([("input", "a"), ("a", "b", "error")], {"a": "gate"})
        self.assertEqual(response.status_code, 201, response.json)
        a, b = response.json["task_ids"]
        loop._run_queued_task(db.get_next_task_atomic())
        admin.cancel_batch(response.json["chain_id"])
        chain.recover_chains()
        self.assertTrue(db.is_task_cancel_requested(a))
        self.assertEqual([db.get_task(i)["status"] for i in (a, b)], ["FAILED", "FAILED"])
        self.assertEqual(create_app().test_client().post(f"/api/tasks/{a}/resume").status_code, 400)

    def test_first_failure_requeues_then_exhaustion_advances_chain(self):
        for has_fallback in (False, True):
            with self.subTest(has_fallback=has_fallback):
                links = [("input", "a"), ("a", "b")]
                if has_fallback:
                    links.append(("a", "fallback", "error"))
                response = self._post_dag(links, node_options={"a": {"max_retries": 1}})
                self.assertEqual(response.status_code, 201, response.json)
                a, b, *fallback = response.json["task_ids"]
                source = json.loads(db.get_task(a)["task_params"])["video_files"][0]["upload_path"]
                with patch.object(loop, "_run_task_process", side_effect=lambda task_id: db.update_task_status(
                    task_id, "FAILED", message="injected failure"
                )), patch.object(loop, "send_event") as event, patch(
                    "app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)
                ):
                    loop._run_queued_task(db.get_next_task_atomic())
                    current = db.get_task(a)
                    self.assertEqual((current["retry_count"], current["status"]), (1, "PENDING"))
                    self.assertEqual(event.call_args.args[0]["status"], "PENDING")
                    self.assertEqual(db.get_task(b)["status"], "WAITING")
                    for task_id in fallback:
                        self.assertEqual(db.get_task(task_id)["status"], "WAITING")
                    self.assertFalse(db.requeue_task_for_retry(a, "duplicate"))

                    loop._run_queued_task(db.get_next_task_atomic())
                current = db.get_task(a)
                self.assertEqual((current["retry_count"], current["status"]), (1, "FAILED"))
                self.assertEqual(db.get_task(b)["status"], "SKIPPED" if has_fallback else "FAILED")
                for task_id in fallback:
                    task = db.get_task(task_id)
                    self.assertEqual(task["status"], "PENDING")
                    self.assertEqual(json.loads(task["task_params"])["video_files"][0]["upload_path"], source)

    def test_fallback_skips_default_descendants_and_is_skipped_on_success(self):
        for status in ("FAILED", "COMPLETED"):
            with self.subTest(status=status):
                response = self._post_dag([
                    ("input", "a"), ("a", "b"), ("a", "c", "error"), ("b", "d"), ("c", "e"),
                ])
                self.assertEqual(response.status_code, 201, response.json)
                a, b, c, d, e = response.json["task_ids"]
                if status == "COMPLETED":
                    self._complete_parent(a)
                else:
                    db.update_task_status(a, status)
                with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
                    chain.recover_chains()
                    chain.advance_chain(a)
                self.assertEqual(
                    [db.get_task(i)["status"] for i in (b, c, d, e)],
                    ["SKIPPED", "PENDING", "SKIPPED", "WAITING"] if status == "FAILED"
                    else ["PENDING", "SKIPPED", "WAITING", "SKIPPED"],
                )

    def test_transcription_error_edge_and_retry_limits(self):
        response = self._post_dag(
            [("input", "a"), ("a", "b", "error")], {"a": "transcribe"},
            {"a": {"max_retries": -1}, "b": {"max_retries": 8}},
        )
        self.assertEqual(response.status_code, 201, response.json)
        a, b = response.json["task_ids"]
        self.assertEqual([db.get_task(i)["max_retries"] for i in (a, b)], [0, 3])
        source = json.loads(db.get_task(a)["task_params"])["media_files"][0]["upload_path"]
        db.update_task_status(a, "FAILED")
        with patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)):
            chain.advance_chain(a)
        child = db.get_task(b)
        self.assertEqual(child["status"], "PENDING")
        self.assertEqual(json.loads(child["task_params"])["video_files"][0]["upload_path"], source)
        db.request_task_cancel(b)
        self.assertFalse(db.requeue_task_for_retry(b, "cannot retry cancelled work"))
        self.assertEqual(db.get_task(b)["retry_count"], 0)
        response = self._post_dag([("input", "a")], node_options={"a": {"max_retries": 1.5}})
        self.assertEqual(response.status_code, 400, response.json)

    def test_recovery_resumes_skipped_cascade_and_all_skipped_batch_is_complete(self):
        response = self._post_dag([("input", "a"), ("a", "b")])
        self.assertEqual(response.status_code, 201, response.json)
        a, b = response.json["task_ids"]
        db.update_task_status(a, "SKIPPED", progress=100)
        self.assertFalse(db.request_task_cancel(a))
        chain.recover_chains()
        chain.send_event.assert_called_once()
        self.assertEqual(chain.send_event.call_args.args[0]["status"], "SKIPPED")
        self.assertEqual(db.get_task(b)["status"], "SKIPPED")
        self.assertEqual(db.get_unfinished_tasks(), [])
        batch_id = response.json["chain_id"]
        self.assertEqual(create_app().test_client().get(f"/api/batches/{batch_id}").json["status"], "COMPLETED")

    def test_migrates_existing_database_with_unlabelled_dag_edges(self):
        old_db = self.root / "old.db"
        with sqlite3.connect(old_db) as conn:
            conn.executescript("""
                CREATE TABLE task_queue (
                    task_id TEXT PRIMARY KEY, created_at DATETIME, updated_at DATETIME, client_ip TEXT,
                    task_category TEXT, status TEXT, task_params TEXT, video_info TEXT, progress INTEGER,
                    message TEXT, result_path TEXT, chain_step INTEGER, chain_next_task_id TEXT
                );
                INSERT INTO task_queue (task_id, status) VALUES ('a', 'COMPLETED'), ('b', 'WAITING');
                CREATE TABLE task_chain_edges (
                    parent_task_id TEXT NOT NULL REFERENCES task_queue(task_id),
                    child_task_id TEXT NOT NULL REFERENCES task_queue(task_id),
                    PRIMARY KEY (parent_task_id, child_task_id)
                );
                INSERT INTO task_chain_edges VALUES ('a', 'b');
            """)
        conn.close()
        with patch.object(db, "DB_PATH", old_db):
            db.init_db()
            db.init_db()
            self.assertEqual(db.get_chain_child_edges("a"), [{"child_task_id": "b", "branch": None}])
            self.assertEqual(db.get_chain_children("a"), ["b"])
            task = db.get_task("a")
            self.assertEqual((task["max_retries"], task["retry_count"]), (0, 0))

    def test_cancel_dag_parent_and_batch(self):
        response = self._post_dag([("input", "a"), ("input", "b"), ("a", "c"), ("a", "d"), ("d", "e")])
        self.assertEqual(response.status_code, 201, response.json)
        a, b, c, d, e = response.json["task_ids"]
        db.update_task_status(c, "PENDING")
        admin.cancel_task(a)
        self.assertEqual([db.get_task(i)["status"] for i in (a, b, c, d, e)],
                         ["FAILED", "PENDING", "FAILED", "FAILED", "FAILED"])
        self.assertEqual(admin.cancel_batch(response.json["chain_id"])["canceled_task_ids"], [b])
        self.assertEqual(db.get_task(b)["status"], "FAILED")

    def test_dag_rejects_invalid_links(self):
        for links, categories, error in (
            ([("b", "a"), ("a", "b")], {}, "循环"),
            ([("input", "a"), ("input", "b"), ("a", "b")], {}, "汇合"),
            ([("input", "a"), ("a", "b")], {"a": "transcribe"}, "下游处理"),
            ([("missing", "a")], {}, "已存在"),
            ([("input", "a"), ("input", "a")], {}, "重复连线"),
            ([("input", str(i)) for i in range(9)], {}, "最多 8"),
        ):
            with self.subTest(links=links):
                response = self._post_dag(links, categories)
                self.assertEqual(response.status_code, 400, response.json)
                self.assertIn(error, response.json["error"])
        self.assertFalse((self.root / "output").exists())

    def test_dag_edge_insert_failure_rolls_back_records_and_directories(self):
        add_edge = db.add_chain_edge

        def insert(parent, child, **kwargs):
            add_edge(parent, child, **kwargs)
            raise RuntimeError("injected edge failure")

        with patch.object(db, "add_chain_edge", side_effect=insert):
            response = self._post_dag([("input", "a"), ("a", "b")])
        self.assertEqual(response.status_code, 500)
        conn = db.get_connection()
        try:
            for table in ("task_queue", "task_batches", "task_batch_items", "task_chain_edges", "workflow_snapshots"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(list((self.root / "output").iterdir()), [])
        self.assertEqual(list((self.root / "upload").iterdir()), [])

    def test_worker_cannot_see_first_step_until_whole_chain_is_committed(self):
        create_task = db.create_task
        def insert(*args, **kwargs):
            create_task(*args, **kwargs)
            # 独立连接模拟 Worker；任何一步写完时都不能看到半条链。
            self.assertIsNone(db.get_task(args[0]))
        with patch.object(db, "create_task", side_effect=insert):
            batch_id, ids, error = self._create_chain()
        self.assertIsNone(error)
        self.assertEqual([db.get_task(i)["status"] for i in ids], ["PENDING", "WAITING"])
        self.assertEqual(len(db.list_batch_items(batch_id)), 2)
        self.assertEqual(db.get_task(ids[0])["chain_next_task_id"], ids[1])

    def test_lite_chain_passes_rknn_enhanced_video_to_transcription(self):
        steps = [
            {"category": "enhance", "params": {"upscale": 4}},
            {"category": "transcribe", "params": {"translate_to": "zh"}},
        ]
        with (
            patch.multiple(config, TRANSCRIPTION_LITE=True, TRANSCRIPTION_TRANSLATOR_PROVIDER="openai_compatible",
                           TRANSCRIPTION_TRANSLATOR_BASE_URL="http://ollama:11434/v1",
                           TRANSCRIPTION_TRANSLATOR_MODEL="qwen", TRANSCRIPTION_TRANSLATOR_API_KEY=""),
            patch.multiple(chains, OUTPUT_ROOT=self.root / "output", UPLOAD_ROOT=self.root / "upload"),
            patch("app.src.Api.task_parsers.enhance.normalize_output_codec", return_value="h265"),
            patch("app.src.Api.routes.transcriptions_handlers.params.build_whisper_model_entry",
                  return_value={"installed": True}),
            patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)),
        ):
            client = create_app().test_client()
            response = client.post("/api/chains", data={
                "file": (io.BytesIO(b"source"), "source.mp4"),
                "steps": json.dumps(steps),
            })
            self.assertEqual(response.status_code, 201, response.json)
            self.assertEqual(set(response.json), {"chain_id", "run_id", "task_ids", "node_task_map"})
            enhance_id, transcribe_id = response.json["task_ids"]
            enhance_params = json.loads(db.get_task(enhance_id)["task_params"])
            self.assertEqual(enhance_params["model_name"], "realesr-general-x4v3")
            self.assertEqual(enhance_params["output_codec"], "h265")
            self.assertTrue(enhance_params["keep_audio"])
            self.assertEqual(db.get_task(transcribe_id)["status"], "WAITING")

            result_path = self.root / "rk-enhanced.mp4"
            result_path.write_bytes(b"enhanced video")
            db.update_task_result(enhance_id, result_path)
            db.update_task_status(enhance_id, "COMPLETED", progress=100)
            chain.advance_chain(enhance_id)

        transcribe_task = db.get_task(transcribe_id)
        self.assertEqual(transcribe_task["status"], "PENDING")
        transcribe_params = json.loads(transcribe_task["task_params"])
        self.assertEqual(transcribe_params["media_files"][0]["upload_path"], str(result_path))
        self.assertEqual(transcribe_params["translate_to"], "zh")
        self.assertEqual(transcribe_params["translator_model"], "qwen")
        self.assertNotIn("translator_api_key", transcribe_params)

    def test_insert_failure_rolls_back_entire_chain(self):
        add_item = db.add_batch_item
        def insert(*args, **kwargs):
            add_item(*args, **kwargs)
            if kwargs["item_label"].startswith("2."):
                raise RuntimeError("injected insertion failure")
        with patch.object(db, "add_batch_item", side_effect=insert):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self._create_chain()
        conn = db.get_connection()
        try:
            for table in ("task_queue", "task_batches", "task_batch_items"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        finally:
            conn.close()

    def _insert_steps(self, first_status="PENDING"):
        for index, status in enumerate((first_status, "WAITING", "WAITING")):
            db.create_task(
                f"{index + 1:04d}", "127.0.0.1",
                {"filename": "missing.mp4", "upload_path": str(self.root / "missing.mp4")}, {},
                task_category="convert", status=status, chain_step=index,
                chain_next_task_id=f"{index + 2:04d}" if index < 2 else None,
            )

    def test_cancel_pending_first_step_terminates_all_successors(self):
        self._insert_steps()
        admin.cancel_task("0001")
        self.assertEqual([db.get_task(f"{i:04d}")["status"] for i in (1, 2, 3)], ["FAILED"] * 3)

    def test_cancel_waiting_middle_step_terminates_successors_only(self):
        self._insert_steps("PROCESSING")
        admin.cancel_task("0002")
        self.assertEqual([db.get_task(f"{i:04d}")["status"] for i in (1, 2, 3)],
                         ["PROCESSING", "FAILED", "FAILED"])

    def test_restart_with_missing_source_fails_chain_without_deleting_links(self):
        self._insert_steps("PROCESSING")
        loop.recover_tasks()
        chain.recover_chains()
        self.assertEqual([db.get_task(f"{i:04d}")["status"] for i in (1, 2, 3)], ["FAILED"] * 3)
        self.assertIn("Recovery failed", db.get_task("0001")["message"])
        # 重启恢复保持幂等，不再留下 WAITING 行。
        loop.recover_tasks()
        chain.recover_chains()
        self.assertEqual(db.get_unfinished_tasks(), [])

    def test_multi_input_and_multi_output_dag_chain(self):
        graph = {
            "inputs": ["in1", "in2"],
            "nodes": [
                {"id": "step_a", "category": "enhance", "params": {"input_type": "Video", "scale": 2}},
                {"id": "step_b", "category": "enhance", "params": {"input_type": "Video", "scale": 2}},
            ],
            "edges": [
                {"source": "in1", "target": "step_a"},
                {"source": "in2", "target": "step_b"},
            ],
        }
        canvas = {
            "version": 1,
            "nodes": [
                {"id": "in1", "kind": "input", "position": {"x": 0, "y": 0}},
                {"id": "in2", "kind": "input", "position": {"x": 0, "y": 200}},
                {"id": "step_a", "kind": "enhance", "position": {"x": 300, "y": 0}},
                {"id": "step_b", "kind": "enhance", "position": {"x": 300, "y": 200}},
                {"id": "out1", "kind": "output", "position": {"x": 600, "y": 0}},
                {"id": "out2", "kind": "output", "position": {"x": 600, "y": 200}},
            ],
            "edges": [
                {"source": "in1", "target": "step_a"},
                {"source": "step_a", "target": "out1"},
                {"source": "in2", "target": "step_b"},
                {"source": "step_b", "target": "out2"},
            ],
        }
        client = create_app().test_client()
        out_root = self.root / "output"
        with (
            patch.multiple(chains, OUTPUT_ROOT=out_root, UPLOAD_ROOT=self.root / "upload"),
            patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)),
        ):
            resp = client.post(
                "/api/chains",
                data={
                    "files": [(io.BytesIO(b"video-one"), "one.mp4"), (io.BytesIO(b"video-two"), "two.mp4")],
                    "file_node_ids": ["in1", "in2"],
                    "graph": json.dumps(graph),
                    "canvas_snapshot": json.dumps(canvas),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(resp.status_code, 201, resp.json)
            chain_id = resp.json["chain_id"]
            task_a = resp.json["node_task_map"]["step_a"]
            task_b = resp.json["node_task_map"]["step_b"]
            info_a = json.loads(db.get_task(task_a)["video_info"])
            info_b = json.loads(db.get_task(task_b)["video_info"])
            self.assertEqual(db.get_task(task_a)["status"], "PENDING")
            self.assertEqual(db.get_task(task_b)["status"], "PENDING")
            self.assertTrue(info_a["upload_path"].endswith("one.mp4"))
            self.assertTrue(info_b["upload_path"].endswith("two.mp4"))

            res_a = out_root / f"run_{task_a}" / "results" / "a.mp4"
            res_b = out_root / f"run_{task_b}" / "results" / "b.mp4"
            res_a.parent.mkdir(parents=True, exist_ok=True)
            res_b.parent.mkdir(parents=True, exist_ok=True)
            res_a.write_bytes(b"out-a")
            res_b.write_bytes(b"out-b")
            db.update_task_status(task_a, "COMPLETED", progress=100, result_path=str(res_a))
            db.update_task_status(task_b, "COMPLETED", progress=100, result_path=str(res_b))

            canvas_resp = client.get(f"/api/chains/{chain_id}/canvas").json
            out_map = {item["node_id"]: item for item in canvas_resp["output_nodes"]}
            self.assertEqual(set(out_map.keys()), {"out1", "out2"})
            self.assertTrue(out_map["out1"]["result_available"])
            self.assertTrue(out_map["out2"]["result_available"])
            self.assertEqual(client.get(f"/api/chains/{chain_id}/outputs/out1/result").data, b"out-a")
            self.assertEqual(client.get(f"/api/chains/{chain_id}/outputs/out2/result").data, b"out-b")


if __name__ == "__main__":
    unittest.main()
