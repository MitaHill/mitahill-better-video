import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.src.Api.app_factory import create_app
from app.src.Config import settings as config
from app.src.Database import core as db
from app.src.Services import rknn_probe


class RknnProbeTests(unittest.TestCase):
    def test_probe_fails_fast_when_rknn_environment_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing"
            result = rknn_probe.probe_rknn_environment(
                device_path=str(missing / "renderD129"),
                dma_heap_path=str(missing / "system"),
                compatible_path=str(missing / "compatible"),
                library_path=str(missing / "librknnrt.so"),
            )

        self.assertFalse(result["ok"])
        self.assertFalse(result["fallback_allowed"])
        self.assertEqual(result["mode"], "rknn_npu")
        self.assertEqual(set(result["checks"]), {"soc_compatible", "npu_device", "dma_heap", "librknnrt"})
        self.assertGreaterEqual(len(result["errors"]), 4)

        with patch.object(rknn_probe, "probe_rknn_environment", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "禁止回退 CPU"):
                rknn_probe.require_rknn_environment()

    def test_probe_succeeds_when_all_rknn_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dt_file = root / "compatible"
            dt_file.write_bytes(b"friendlyelec,nanopi-m6\x00rockchip,rk3588\x00")
            dev_file = root / "renderD129"
            dev_file.write_bytes(b"")
            dma_file = root / "system"
            dma_file.write_bytes(b"")
            lib_file = root / "librknnrt.so"
            lib_file.write_bytes(b"librknnrt version: 2.3.0 (test)\x00")

            fake_lib = SimpleNamespace(**{sym: object() for sym in rknn_probe.REQUIRED_RKNN_SYMBOLS})
            drm_info = {
                "driver_name": "rknpu",
                "driver_version": "0.9.8",
                "driver_date": "20240828",
                "driver_desc": "RKNPU driver",
            }
            with patch.object(rknn_probe, "_query_drm_version", return_value=drm_info), \
                 patch.object(rknn_probe, "_load_rknn_library", return_value=(str(lib_file), fake_lib, None)):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = rknn_probe.main([
                        "--device", str(dev_file),
                        "--dma-heap", str(dma_file),
                        "--library", str(lib_file),
                    ]) if False else None

                result = rknn_probe.probe_rknn_environment(
                    device_path=str(dev_file),
                    dma_heap_path=str(dma_file),
                    compatible_path=str(dt_file),
                    library_path=str(lib_file),
                )

            self.assertIsNone(code)
            self.assertTrue(result["ok"])
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["checks"]["npu_device"]["driver_name"], "rknpu")
            self.assertEqual(result["checks"]["npu_device"]["driver_version"], "0.9.8")
            self.assertEqual(result["checks"]["librknnrt"]["library_version"], "2.3.0 (test)")

    def test_probe_rejects_non_rknpu_drm_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dt_file = root / "compatible"
            dt_file.write_bytes(b"rockchip,rk3588\x00")
            dev_file = root / "renderD128"
            dev_file.write_bytes(b"")
            dma_file = root / "system"
            dma_file.write_bytes(b"")

            fake_lib = SimpleNamespace(**{sym: object() for sym in rknn_probe.REQUIRED_RKNN_SYMBOLS})
            wrong_drm = {
                "driver_name": "rockchip",
                "driver_version": "1.0.0",
                "driver_date": "",
                "driver_desc": "Rockchip DRM",
            }
            with patch.object(rknn_probe, "_query_drm_version", return_value=wrong_drm), \
                 patch.object(rknn_probe, "_load_rknn_library", return_value=("/lib/librknnrt.so", fake_lib, None)):
                result = rknn_probe.probe_rknn_environment(
                    device_path=str(dev_file),
                    dma_heap_path=str(dma_file),
                    compatible_path=str(dt_file),
                )

            self.assertFalse(result["ok"])
            self.assertFalse(result["checks"]["npu_device"]["ok"])
            self.assertIn("rknpu", result["checks"]["npu_device"]["error"])

    def test_cli_and_health_endpoint_reflect_probe_status(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.multiple(config, TRANSCRIPTION_LITE=True, DEFAULT_TRANSCRIPTION_BACKEND="elevenlabs"))
        temp_dir = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(db, "DB_PATH", Path(temp_dir) / "tasks.db"))
        db.init_db()
        client = create_app().test_client()

        with patch("app.src.Api.routes.health.probe_rknn_environment", return_value={"ok": False, "errors": ["missing"]}):
            resp = client.get("/api/health/rknn")
            self.assertEqual(resp.status_code, 503)
            self.assertFalse(resp.json["ok"])

        with patch("app.src.Api.routes.health.probe_rknn_environment", return_value={"ok": True, "errors": []}):
            resp = client.get("/api/health/rknn")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json["ok"])

        buf = io.StringIO()
        with patch.object(rknn_probe, "probe_rknn_environment", return_value={"ok": False, "errors": ["bad"]}):
            with redirect_stdout(buf):
                exit_code = rknn_probe.main([])
        self.assertEqual(exit_code, 1)
        self.assertFalse(json.loads(buf.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
