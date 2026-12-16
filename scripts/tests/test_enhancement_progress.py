import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.src.Api.services import batch_tasks
from app.src.Database import core as db
from app.src.Media import segmenter
from app.src.Notifications.events import _event_priority
from app.src.Worker.pipelines.enhancement import pipeline


class EnhancementProgressTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "input.mp4"
        self.source.write_bytes(b"video")
        self.events = []
        self.encodes = []
        self.stub(db, "DB_PATH", self.root / "tasks.db")
        db.init_db()
        db.create_task("1234", "localhost", {
            "input_type": "Video", "upload_path": str(self.source), "model_name": "test",
            "upscale": 2, "tile": 0, "output_codec": "h264",
        }, {})
        self.stub(pipeline, "task_run_directory", return_value=self.root)
        self.stub(pipeline, "generate_previews")
        model = self.stub(pipeline, "build_model").return_value
        model.enhance_to_file.side_effect = lambda src, dst, scale: dst.write_bytes(b"sr")
        self.stub(segmenter, "get_video_fps", return_value=30)
        self.stub(segmenter, "get_gpu_utilization", return_value=0)
        self.stub(segmenter, "set_preview_from_path")
        self.stub(segmenter.config, "SEGMENT_TIME_SECONDS", 10)
        self.stub(segmenter.config, "FFMPEG_USE_GPU", False)
        self.stub(segmenter.config, "TRANSCRIPTION_LITE", False)
        self.stub(segmenter.config, "EVENT_FLUSH_SECONDS", 0)
        self.stub(segmenter.config, "PROGRESS_FLUSH_SECONDS", 0)
        self.writes = self.stub(db, "update_task_status", wraps=db.update_task_status)
        for module in (pipeline, segmenter):
            self.stub(module, "normalize_output_codec", return_value="h264")
            self.stub(module, "get_video_encoder", return_value="libx264")
            self.stub(module, "send_event", side_effect=self.events.append)
            self.stub(module, "run_ffmpeg", side_effect=self.encode)

    def stub(self, obj, name, *args, **kwargs):
        patcher = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def encode(self, args, **kwargs):
        self.encodes.append((self.events[-1], db.get_task("1234")))
        Path(args[-1]).write_bytes(b"encoded")

    def process(self, actual, estimates=None, cached_first=False):
        self.stub(pipeline, "get_video_duration", return_value=10 * len(actual))
        probes = {}
        for i, size in enumerate(actual):
            path = self.source if len(actual) == 1 else self.root / "segments" / f"seg_{i:03d}.mp4"
            path.parent.mkdir(exist_ok=True)
            path.touch()
            probes[path] = (estimates or actual)[i]
            if i == 0 and cached_first:
                encoded = path.with_name(f"{path.stem}_sr.mp4")
                encoded.write_bytes(b"encoded")
                probes[encoded] = size
                db.upsert_segment("1234", "seg_0_10", 1, 1, size, size)
                db.update_segment_progress("1234", "seg_0_10", size)
            work = path.parent / f"tmp_{path.stem}"
            (work / "in").mkdir(parents=True, exist_ok=True)
            (work / "audio.m4a").touch()
            for frame in range(1, size + 1):
                (work / "in" / f"f_{frame:06d}.jpg").write_bytes(str(frame).encode())
        self.stub(pipeline, "get_video_total_frames", side_effect=probes.__getitem__)
        pipeline.process_enhancement_task(db.get_task("1234"))

    def check_progress(self, total):
        task = db.get_task("1234")
        self.assertEqual(task["status"], "COMPLETED", task["message"])
        self.assertEqual(db.get_task_progress("1234")["total_frames"], total)
        writes = [dict(call.kwargs, progress=call.args[2], status=call.args[1])
                  for call in self.writes.call_args_list]
        for records in (writes, self.events):
            values = [r["progress"] for r in records]
            self.assertEqual(values, sorted(values))
            self.assertEqual(values[:3], [0, 1, 1])
            self.assertEqual(values[-1], 100)
            for record in records:
                self.assertEqual(record["progress"] == 100, record["status"] == "COMPLETED")
                if "unit_done" in record:
                    self.assertLessEqual(0, record["unit_done"])
                    self.assertLessEqual(record["unit_done"], record["unit_total"])
            self.assertEqual((records[-1]["unit_done"], records[-1]["unit_total"]), (total, total))
        for event, row in self.encodes:
            for key in ("progress", "stage", "unit_done", "unit_total"):
                self.assertEqual(event[key], row[key])
            self.assertGreater(_event_priority(event), 0)

    def test_frame_ratio_and_single_encode_before_completion(self):
        self.assertEqual(segmenter.enhance_progress(33, 1795), 2)
        self.assertEqual(segmenter.enhance_progress(608, 1795), 32)
        self.process([4], [99])
        self.check_progress(4)
        self.assertEqual([e["progress"] for e in self.events if e["stage"] == "enhance"], [23, 47, 71, 95])
        self.assertEqual([(e["stage"], e["progress"]) for e, _ in self.encodes], [("encode", 96)])

    def test_three_unequal_segments_use_global_frame_ratio(self):
        self.process([2, 7, 1])
        self.check_progress(10)
        self.assertEqual([(e["stage"], e["progress"]) for e, _ in self.encodes],
                         [("encode", 19), ("encode", 85), ("encode", 96), ("merge", 98)])

    def test_probe_drift_corrects_offsets_and_never_rewinds(self):
        self.process([4, 10, 2], [1, 1, 3])
        self.check_progress(16)
        frames = [e for e in self.events if e["stage"] == "enhance"]
        self.assertEqual([e["unit_done"] for e in frames], list(range(1, 17)))
        self.assertEqual([e["unit_total"] for e in frames], [8] * 4 + [17] * 10 + [16] * 2)
        for i, (start, end) in enumerate([(1, 4), (5, 14), (15, 16)]):
            saved = db.get_segment_progress("1234", f"seg_{10*i}_{10*(i+1)}")
            self.assertEqual((saved["start_frame"], saved["end_frame"]), (start, end))
            self.assertEqual(saved["last_done_frame"], end - start + 1)

    def test_resume_preview_only_counts_contiguous_written_frames(self):
        db.upsert_segment("1234", "full_1_6", 1, 1, 6, 6)
        db.update_segment_progress("1234", "full_1_6", 6)
        out = self.root / "tmp_input" / "out"
        out.mkdir(parents=True)
        for i in (1, 2, 4):
            (out / f"f_{i:06d}.jpg").write_bytes(b"sr")
        self.process([6])
        self.check_progress(6)
        frames = [e for e in self.events if e["stage"] == "enhance"]
        self.assertTrue(frames[0]["preview_reset"])
        self.assertEqual(frames[0]["preview_frame"], 2)
        self.assertEqual([e["unit_done"] for e in frames], [2, 3, 4, 5, 6])

    def test_cached_segment_and_throttled_events_keep_actual_counts(self):
        self.stub(segmenter.config, "PREVIEW_EVERY_N_FRAMES", 100)
        self.stub(segmenter.config, "EVENT_FLUSH_SECONDS", 60)
        self.stub(segmenter.config, "PROGRESS_FLUSH_SECONDS", 60)
        self.process([5, 3, 2], [2, 3, 2], cached_first=True)
        self.check_progress(10)
        self.assertEqual([e["unit_done"] for e in self.events if e["stage"] == "enhance"], [6, 9])
        self.assertEqual([(e["stage"], e["unit_done"]) for e, _ in self.encodes],
                         [("encode", 8), ("encode", 10), ("merge", 10)])
        self.assertEqual(db.get_segment_progress("1234", "seg_10_20")["last_done_frame"], 3)

    def test_missing_output_cannot_complete(self):
        self.stub(segmenter, "run_ffmpeg")
        with self.assertLogs(pipeline.logger, level="ERROR"):
            self.process([2])
        self.assertEqual(db.get_task("1234")["status"], "FAILED")
        self.assertEqual(self.events[-1]["stage"], "failed")
        self.assertTrue(all(e.get("progress", 0) < 100 for e in self.events))

    def test_batch_event_overlay_advances_timestamps_above_stale_db_poll(self):
        batch_id = db.create_batch("chain")
        db.add_batch_item(batch_id, "1234", "enhance", "1.enhance", node_id="sr_1")
        db.update_task_status(
            "1234", "PROCESSING", 2, "正在增强视频",
            stage="enhance", unit_done=99, unit_total=38478, unit_label="帧",
        )
        polled = batch_tasks.get_batch_status(batch_id, output_root=self.root)
        self.assertEqual(polled["children"][0]["unit_done"], 99)

        live_event = {
            "task_id": "1234",
            "status": "PROCESSING",
            "stage": "enhance",
            "progress": 2,
            "unit_done": 125,
            "unit_total": 38478,
            "unit_label": "帧",
            "updated_at": "2099-01-01T00:00:05+00:00",
        }
        broadcast = batch_tasks.get_batch_status(batch_id, event=live_event, output_root=self.root)
        self.assertEqual(broadcast["children"][0]["unit_done"], 125)
        self.assertEqual(broadcast["children"][0]["updated_at"], "2099-01-01T00:00:05+00:00")
        self.assertEqual(broadcast["updated_at"], "2099-01-01T00:00:05+00:00")
        self.assertGreater(broadcast["children"][0]["updated_at"], polled["children"][0]["updated_at"])
        self.assertGreater(broadcast["updated_at"], polled["updated_at"])
