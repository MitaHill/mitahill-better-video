import io
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.src.Api.app_factory import create_app
from app.src.Api.routes import chains
from app.src.Api.services import chain_tasks
from app.src.Config import settings as config
from app.src.Database import admin, core as db
from app.src.Worker import chain, loop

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

    def get_chain_children(self, task_id):
        return []

    def release_waiting_chain_task(self, task_id, params, video_info):
        self.params_writes[task_id] = params
        self.video_info_writes[task_id] = video_info
        return self.update_task_status(task_id, "PENDING", expected_status="WAITING")

    def update_task_status(self, task_id, status, progress=None, message=None, *, expected_status=None):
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

    def _post_dag(self, links, categories=None):
        categories = categories or {}
        node_ids = dict.fromkeys(target for _, target in links)
        graph = {
            "nodes": [{"id": node_id, "category": categories.get(node_id, "convert")} for node_id in node_ids],
            "edges": [{"source": source, "target": target} for source, target in links],
        }
        with (
            patch.object(config, "TRANSCRIPTION_LITE", False),
            patch.multiple(chains, OUTPUT_ROOT=self.root / "output", UPLOAD_ROOT=self.root / "upload"),
            patch("app.src.Api.services.uploads.ffprobe_info", return_value=dict(FAKE_PROBE)),
            patch("app.src.Utils.media_items.ffprobe_info", return_value=dict(FAKE_PROBE)),
        ):
            return create_app().test_client().post("/api/chains", data={
                "file": (io.BytesIO(b"source"), "source.mp4"),
                "graph": json.dumps(graph),
            })

    def _complete_parent(self, task_id):
        result = self.root / "result.mp4"
        result.write_bytes(b"result")
        db.update_task_result(task_id, result)
        db.update_task_status(task_id, "COMPLETED", progress=100)
        return result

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
            for table in ("task_queue", "task_batches", "task_batch_items", "task_chain_edges"):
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
            self.assertEqual(set(response.json), {"chain_id", "task_ids"})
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


if __name__ == "__main__":
    unittest.main()
