import hashlib
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.src.Data import rknn_sr_models
from app.src.Media import rknn_upscaler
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
                finally:
                    up.close()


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
