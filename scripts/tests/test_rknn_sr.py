import hashlib
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from app.src.Data import rknn_sr_models
from app.src.Media import rknn_upscaler, segmenter, upscaler
from app.src.Notifications import events
from app.src.Services.rknn_lock import rknn_npu_lock


class RknnLockTests(unittest.TestCase):
    def test_rknn_npu_lock_serializes_concurrent_callers(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = str(Path(tmp) / ".rknn_npu.lock")
            events = []

            def worker(name, hold_sec):
                with rknn_npu_lock(name, lock_path=lock_file):
                    events.append((name, "enter", time.monotonic()))
                    time.sleep(hold_sec)
                    events.append((name, "exit", time.monotonic()))

            t1 = threading.Thread(target=worker, args=("whisper", 0.15))
            t2 = threading.Thread(target=worker, args=("sr", 0.05))
            t1.start()
            time.sleep(0.03)
            t2.start()
            t1.join()
            t2.join()

            self.assertEqual([e[0] for e in events], ["whisper", "whisper", "sr", "sr"])
            self.assertGreaterEqual(events[2][2], events[1][2] - 0.005)


class RknnSrModelsTests(unittest.TestCase):
    def test_catalog_contains_fp16_and_int8_models(self):
        self.assertIn("realesr-general-x4v3", rknn_sr_models.RKNN_SR_MODELS)
        self.assertIn("realesr-general-x4v3-int8", rknn_sr_models.RKNN_SR_MODELS)

    def test_ensure_rknn_sr_model_downloads_and_verifies_sha256(self):
        fake_bytes = b"RKNN_FAKE_MODEL_PAYLOAD"
        fake_sha = hashlib.sha256(fake_bytes).hexdigest()
        fake_spec = {
            **rknn_sr_models.RKNN_SR_MODELS["realesr-general-x4v3"],
            "sha256": fake_sha,
        }

        def fake_requests_download(_url, target_tmp: Path):
            target_tmp.write_bytes(fake_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            models_dir = Path(tmp)
            with (
                patch.object(rknn_sr_models, "get_rknn_sr_model_spec", return_value=fake_spec),
                patch.object(rknn_sr_models, "_download_with_aria2", return_value=False),
                patch.object(rknn_sr_models, "_download_with_requests", side_effect=fake_requests_download) as mock_dl,
            ):
                path1 = rknn_sr_models.ensure_rknn_sr_model("realesr-general-x4v3", models_dir=models_dir)
                self.assertTrue(path1.is_file())
                self.assertEqual(path1.read_bytes(), fake_bytes)
                self.assertEqual(mock_dl.call_count, 1)

                # Second call reuses verified cached file without re-downloading
                path2 = rknn_sr_models.ensure_rknn_sr_model("realesr-general-x4v3", models_dir=models_dir)
                self.assertEqual(path1, path2)
                self.assertEqual(mock_dl.call_count, 1)


class _FakeCoreSession:
    def __init__(self, _lib, _model_bytes, core_mask, tile_size, scale):
        self.core_mask = core_mask
        self.tile_size = tile_size
        self.scale = scale
        self.calls = 0

    def infer_tile_rgb(self, tile_rgb_uint8: np.ndarray) -> np.ndarray:
        self.calls += 1
        assert tile_rgb_uint8.shape == (self.tile_size, self.tile_size, 3)
        return np.repeat(np.repeat(tile_rgb_uint8, self.scale, axis=0), self.scale, axis=1)

    def close(self):
        return None


class RknnUpscalerTilingTests(unittest.TestCase):
    def test_tiling_reconstructs_exact_dimensions_and_outscale(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_model = Path(tmp) / "fake.rknn"
            fake_model.write_bytes(b"fake")
            lock_file = str(Path(tmp) / ".lock")
            with (
                patch.object(rknn_upscaler, "require_rknn_environment", return_value={"ok": True}),
                patch.object(rknn_upscaler, "ensure_rknn_sr_model", return_value=fake_model),
                patch.object(rknn_upscaler, "_load_librknnrt", return_value=object()),
                patch.object(rknn_upscaler, "_RknnCoreSession", _FakeCoreSession),
                patch.dict("os.environ", {"RKNN_NPU_LOCK_PATH": lock_file}),
            ):
                up = rknn_upscaler.RKNNUpscaler("realesr-general-x4v3", tile_pad=16, num_cores=2, thermal_limit_c=0)
                try:
                    # 210x150 requires multiple 128x128 tiles with step=96
                    img = np.zeros((150, 210, 3), dtype=np.uint8)
                    img[:, :, 0] = 30
                    img[:, :, 1] = 120
                    img[:, :, 2] = 220

                    out4, mode = up.enhance(img, outscale=4)
                    self.assertEqual(mode, "RGB")
                    self.assertEqual(out4.shape, (600, 840, 3))
                    self.assertTrue(np.array_equal(out4[100, 100], np.array([30, 120, 220], dtype=np.uint8)))

                    out2, _ = up.enhance(img, outscale=2)
                    self.assertEqual(out2.shape, (300, 420, 3))

                    img[40:55, 95:110, 0] = 200
                    out_rgb = up.enhance_rgb(img)
                    expected = np.repeat(np.repeat(img, 4, axis=0), 4, axis=1)
                    np.testing.assert_array_equal(out_rgb, expected)
                    out_rgb2 = up.enhance_rgb(img, outscale=2)
                    self.assertEqual(out_rgb2.shape, (300, 420, 3))
                    np.testing.assert_array_equal(out_rgb2[25, 25], img[0, 0])
                finally:
                    up.close()


class RknnFrameFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.input_path = Path(tmp.name) / "input.png"
        self.output_path = Path(tmp.name) / "output.jpg"
        self.img_bgr = np.full((16, 16, 3), [20, 100, 200], dtype=np.uint8)
        self.assertTrue(cv2.imwrite(str(self.input_path), self.img_bgr))
        with (
            patch.object(upscaler, "_use_rknn_backend", return_value=True),
            patch.object(rknn_upscaler, "RKNNUpscaler") as model,
        ):
            self.up = upscaler.build_model("model", 2, 128, 16, True, self.input_path.parent)
        self.infer = model.return_value.enhance_rgb
        self.infer.side_effect = lambda rgb, outscale: rgb.repeat(outscale, axis=0).repeat(outscale, axis=1)

    def test_enhance_to_file_uses_rgb_inference_and_jpeg_quality_95(self):
        with patch.object(cv2, "imwrite", wraps=cv2.imwrite) as write:
            self.up.enhance_to_file(self.input_path, self.output_path)
        np.testing.assert_array_equal(self.infer.call_args.args[0], self.img_bgr[:, :, ::-1])
        self.assertEqual(write.call_args.args[2], [cv2.IMWRITE_JPEG_QUALITY, 95])
        output = cv2.imread(str(self.output_path))
        self.assertEqual(output.shape, (32, 32, 3))
        np.testing.assert_allclose(output[0, 0], self.img_bgr[0, 0], atol=2)

    def test_decode_and_encode_failures_raise(self):
        with self.assertRaisesRegex(RuntimeError, "Failed to read frame"):
            self.up.enhance_to_file(self.input_path.with_name("missing.jpg"), self.output_path)
        self.infer.assert_not_called()

        for failure in (None, cv2.error("encode failed")):
            with (
                patch.object(cv2, "imwrite", return_value=False, side_effect=failure),
                self.assertRaisesRegex(RuntimeError, "Failed to write frame"),
            ):
                self.up.enhance_to_file(self.input_path, self.output_path)
            self.assertFalse(self.output_path.exists())


class SegmentFramePipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.input_path = root / "segment.mp4"
        self.output_path = root / "upscaled.mp4"
        work_dir = root / "tmp_segment"
        self.frames_in = work_dir / "in"
        self.frames_out = work_dir / "out"
        self.frames_in.mkdir(parents=True)
        self.frame_data = [b"first", b"second", b"first", b"last"]
        for index, data in enumerate(self.frame_data, 1):
            (self.frames_in / f"f_{index:06d}.jpg").write_bytes(data)
        (work_dir / "audio.m4a").touch()

        self.run_ffmpeg = self._patch(segmenter, "run_ffmpeg")
        self._patch(segmenter, "get_video_fps", return_value=30.0)
        self._patch(segmenter, "normalize_output_codec", return_value="h264")
        self._patch(segmenter, "get_video_encoder", return_value="libx264")
        self._patch(segmenter.config, "FFMPEG_USE_GPU", False)
        self._patch(segmenter.config, "TRANSCRIPTION_LITE", False)

    def _patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _upsampler(self):
        model = Mock(spec=["prepare_input", "infer_prepared", "save_output"])
        model.prepare_input.side_effect = lambda path: path.read_bytes()
        model.infer_prepared.side_effect = lambda data, scale: data * scale
        model.save_output.side_effect = lambda data, path: path.write_bytes(data)
        return model

    def _process(self, model, **kwargs):
        segmenter.process_video_with_model(
            self.input_path, self.output_path, model, {"upscale": 2}, **kwargs
        )

    def _assert_complete(self):
        self.run_ffmpeg.assert_called_once()
        self.assertEqual(
            [path.read_bytes() for path in sorted(self.frames_out.glob("*.jpg"))],
            [data * 2 for data in self.frame_data],
        )

    def test_pipeline_overlaps_io_and_preserves_dedup_preview_and_progress(self):
        first_write_started = threading.Event()
        second_inferred = threading.Event()
        second_prepared = threading.Event()
        caller = threading.get_ident()
        writer_threads = set()

        def prepare(path):
            self.assertNotEqual(threading.get_ident(), caller)
            data = path.read_bytes()
            if data == b"second":
                second_prepared.set()
            return data

        def infer(data, scale):
            self.assertEqual(threading.get_ident(), caller)
            if data == b"first":
                self.assertTrue(second_prepared.wait(timeout=2))
            if data == b"second":
                self.assertTrue(first_write_started.wait(timeout=2))
                second_inferred.set()
            return data * scale

        def save(data, path):
            writer_threads.add(threading.get_ident())
            if path.name == "f_000001.jpg":
                first_write_started.set()
                self.assertTrue(second_inferred.wait(timeout=2))
            path.write_bytes(data)

        def emit(payload):
            if payload["stage"] == "encode":
                self.assertEqual(threading.get_ident(), caller)
                return
            self.assertIn(threading.get_ident(), writer_threads)
            self.assertEqual(payload["preview_frame"], payload["segment_frame"])

        model = self._upsampler()
        model.prepare_input.side_effect = prepare
        model.infer_prepared.side_effect = infer
        model.save_output.side_effect = save
        sent = self._patch(segmenter, "send_event", side_effect=emit)
        self._patch(segmenter, "get_gpu_utilization")
        self._patch(segmenter, "set_preview_from_path")
        self._patch(segmenter.db, "update_task_status")
        progress = self._patch(segmenter.db, "update_segment_progress")
        self._patch(segmenter.config, "PREVIEW_EVERY_N_FRAMES", 1)
        self._patch(segmenter.config, "EVENT_FLUSH_SECONDS", 0.0)
        self._patch(segmenter.config, "PROGRESS_FLUSH_SECONDS", 0.0)
        original = self.input_path.with_name("preview_original.jpg")
        upscaled = self.input_path.with_name("preview_upscaled.jpg")

        self._process(
            model, task_id="task", segment_key="segment",
            preview_original_path=original, preview_upscaled_path=upscaled,
        )
        self._assert_complete()
        self.assertEqual(len(writer_threads), 1)
        self.assertNotIn(caller, writer_threads)
        self.assertEqual(model.infer_prepared.call_count, 3)
        self.assertEqual(model.prepare_input.call_count, 3)
        events = [call.args[0] for call in sent.call_args_list]
        self.assertEqual([event["segment_frame"] for event in events[:-1]], [1, 2, 3, 4])
        self.assertEqual((events[-1]["stage"], events[-1]["progress"]), ("encode", 96))
        self.assertEqual(progress.call_args.args[-1], 4)
        self.assertEqual(original.read_bytes(), b"last")
        self.assertEqual(upscaled.read_bytes(), b"lastlast")

    def test_copy_waits_for_immediately_preceding_frame(self):
        (self.frames_in / "f_000002.jpg").write_bytes(b"first")
        self.frame_data[1] = b"first"
        model = self._upsampler()

        def save(data, path):
            if path.name == "f_000001.jpg":
                time.sleep(0.02)
            path.write_bytes(data)

        model.save_output.side_effect = save
        self._process(model)
        self._assert_complete()
        self.assertEqual(model.infer_prepared.call_count, 2)

    def test_final_write_failure_propagates_before_flush_and_recombine(self):
        model = self._upsampler()

        def save(data, path):
            if path.name == "f_000004.jpg":
                raise RuntimeError("JPEG write failed")
            path.write_bytes(data)

        model.save_output.side_effect = save
        recorder = self._patch(segmenter, "ProgressRecorder").return_value
        with self.assertRaisesRegex(RuntimeError, "JPEG write failed"):
            self._process(model, task_id="task", segment_key="segment")
        recorder.flush.assert_not_called()
        self.run_ffmpeg.assert_not_called()

    def test_legacy_enhance_to_file_runs_synchronously(self):
        caller = threading.get_ident()
        model = Mock(spec=["enhance_to_file"])

        def enhance(input_path, output_path, outscale):
            self.assertEqual(threading.get_ident(), caller)
            output_path.write_bytes(input_path.read_bytes() * outscale)

        model.enhance_to_file.side_effect = enhance
        self._process(model)
        self._assert_complete()
        self.assertEqual(model.enhance_to_file.call_count, 3)


class EventSenderTests(unittest.TestCase):
    def test_reuses_session_and_drops_old_progress_without_waiting_for_http(self):
        sender = events._EventSender(max_pending=3)
        first_started = threading.Event()
        release_first = threading.Event()
        seen = []

        def post(endpoint, json, timeout, headers):
            seen.append((endpoint, json, headers))
            if len(seen) == 1:
                first_started.set()
                release_first.wait(timeout=5)

        with (
            patch.object(events, "_sender", sender),
            patch.object(events.config, "EVENTS_ENDPOINT", "http://localhost/events"),
            patch.object(events.config, "EVENTS_SHARED_TOKEN", "test-token"),
            patch.object(events.requests, "Session") as factory,
        ):
            factory.return_value.__enter__.return_value.post.side_effect = post
            try:
                events.send_event({"task_id": "a", "status": "PROCESSING", "unit_done": 0})
                self.assertTrue(first_started.wait(timeout=2))
                events.send_event({"task_id": "a", "status": "PROCESSING", "preview_reset": True})
                for index in range(1, 5):
                    events.send_event({"task_id": "a", "status": "PROCESSING", "unit_done": index})
                self.assertEqual(len(seen), 1)
            finally:
                release_first.set()
                sender.close()
            factory.assert_called_once_with()
        self.assertEqual([payload.get("unit_done") for _, payload, _ in seen], [0, None, 3, 4])
        self.assertTrue(seen[1][1]["preview_reset"])
        self.assertTrue(all(headers == {"X-Event-Token": "test-token"} for _, _, headers in seen))


class RknnNpuMetricsTests(unittest.TestCase):
    def test_parse_debug_and_devfreq_loads(self):
        from app.src.Services import gpu_sampler_service as sampler

        rows = sampler.parse_rknpu_debug_load("NPU load:  Core0: 68%, Core1: 72%, Core2: 60%,\n", temperature_c=78.5)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["gpu_name"] for r in rows], ["NPU Core 0", "NPU Core 1", "NPU Core 2"])
        self.assertEqual([r["utilization_gpu"] for r in rows], [68.0, 72.0, 60.0])
        self.assertEqual(rows[0]["temperature_c"], 78.5)

        fallback = sampler.parse_rknpu_devfreq_load("85@800000000Hz\n", temperature_c=71.0)
        self.assertEqual(len(fallback), 1)
        self.assertEqual(fallback[0]["gpu_name"], "RK3588 NPU")
        self.assertEqual(fallback[0]["utilization_gpu"], 85.0)

    def test_read_rknn_npu_rows_prefers_debugfs_then_devfreq(self):
        from app.src.Services import gpu_sampler_service as sampler

        with tempfile.TemporaryDirectory() as tmp:
            debug_file = Path(tmp) / "debug_load"
            devfreq_file = Path(tmp) / "devfreq_load"
            devfreq_file.write_text("100@800000000Hz\n", encoding="utf-8")

            with patch.object(sampler, "_read_npu_temperature_c", return_value=75.0):
                rows_fallback = sampler.read_rknn_npu_rows(
                    debug_load_path=debug_file,
                    devfreq_load_path=devfreq_file,
                )
                self.assertEqual(len(rows_fallback), 1)
                self.assertEqual(rows_fallback[0]["gpu_name"], "RK3588 NPU")

                debug_file.write_text("NPU load:  Core0: 50%, Core1: 55%, Core2: 45%,\n", encoding="utf-8")
                rows_debug = sampler.read_rknn_npu_rows(
                    debug_load_path=debug_file,
                    devfreq_load_path=devfreq_file,
                )
                self.assertEqual(len(rows_debug), 3)
                self.assertEqual(rows_debug[1]["utilization_gpu"], 55.0)


class RkmppEncoderTests(unittest.TestCase):
    def test_rkmpp_only_lists_supported_hardware_codecs_without_cpu_fallback(self):
        from app.src.Utils import ffmpeg

        ffmpeg.reset_ffmpeg_encoders_cache()
        try:
            with (
                patch.dict("os.environ", {"BETTERVIDEO_TRANSCRIPTION_LITE": "1"}),
                patch.object(
                    ffmpeg,
                    "get_ffmpeg_encoders",
                    return_value=frozenset({"h264_rkmpp", "hevc_rkmpp", "libx264", "libx265"}),
                ),
                patch.object(ffmpeg, "_can_use_encoder", side_effect=lambda enc: enc in {"h264_rkmpp", "hevc_rkmpp"}),
            ):
                self.assertEqual(ffmpeg.get_available_output_codecs(), ["h264", "h265"])
                self.assertEqual(ffmpeg.get_video_encoder("h264"), "h264_rkmpp")
                self.assertEqual(ffmpeg.get_video_encoder("h265"), "hevc_rkmpp")
                self.assertEqual(
                    ffmpeg.build_rkmpp_encode_args("h265", 20),
                    ["-c:v", "hevc_rkmpp", "-rc_mode", "CQP", "-qp_init", "20", "-pix_fmt", "nv12"],
                )
                with self.assertRaises(RuntimeError):
                    ffmpeg.get_video_encoder("av1")

            with (
                patch.dict("os.environ", {"BETTERVIDEO_TRANSCRIPTION_LITE": "1"}),
                patch.object(ffmpeg, "get_ffmpeg_encoders", return_value=frozenset({"libx264", "libx265"})),
                patch.object(ffmpeg, "_can_use_encoder", return_value=True),
            ):
                self.assertEqual(ffmpeg.get_available_output_codecs(), [])
        finally:
            ffmpeg.reset_ffmpeg_encoders_cache()


if __name__ == "__main__":
    unittest.main()
