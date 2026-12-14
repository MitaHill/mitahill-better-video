import ctypes
import logging
import math
import os
import queue
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.src.Data.rknn_sr_models import (
    DEFAULT_RKNN_SR_MODEL_ID,
    ensure_rknn_sr_model,
    get_rknn_sr_model_spec,
)
from app.src.Services.rknn_lock import rknn_npu_lock
from app.src.Services.rknn_probe import DEFAULT_LIBRARY_CANDIDATES, require_rknn_environment

logger = logging.getLogger("RKNN_UPSCALER")

RKNN_TENSOR_UINT8 = 3
RKNN_TENSOR_NHWC = 1
RKNN_CORE_MASKS = (1, 2, 4)  # CORE_0, CORE_1, CORE_2


class _RknnInput(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("buf", ctypes.c_void_p),
        ("size", ctypes.c_uint32),
        ("pass_through", ctypes.c_uint8),
        ("type", ctypes.c_int),
        ("fmt", ctypes.c_int),
    ]


class _RknnOutput(ctypes.Structure):
    _fields_ = [
        ("want_float", ctypes.c_uint8),
        ("is_prealloc", ctypes.c_uint8),
        ("index", ctypes.c_uint32),
        ("buf", ctypes.c_void_p),
        ("size", ctypes.c_uint32),
    ]


def _load_librknnrt(explicit_path: str = ""):
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_path = str(os.getenv("RKNN_LIBRARY_PATH") or "").strip()
    if env_path and env_path not in candidates:
        candidates.append(env_path)
    for item in DEFAULT_LIBRARY_CANDIDATES:
        if item not in candidates:
            candidates.append(item)

    errors = []
    for candidate in candidates:
        try:
            lib = ctypes.CDLL(candidate)
            lib.rknn_init.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            lib.rknn_init.restype = ctypes.c_int
            lib.rknn_set_core_mask.argtypes = [ctypes.c_uint64, ctypes.c_int]
            lib.rknn_set_core_mask.restype = ctypes.c_int
            lib.rknn_inputs_set.argtypes = [ctypes.c_uint64, ctypes.c_uint32, ctypes.POINTER(_RknnInput)]
            lib.rknn_inputs_set.restype = ctypes.c_int
            lib.rknn_run.argtypes = [ctypes.c_uint64, ctypes.c_void_p]
            lib.rknn_run.restype = ctypes.c_int
            lib.rknn_outputs_get.argtypes = [ctypes.c_uint64, ctypes.c_uint32, ctypes.POINTER(_RknnOutput), ctypes.c_void_p]
            lib.rknn_outputs_get.restype = ctypes.c_int
            lib.rknn_outputs_release.argtypes = [ctypes.c_uint64, ctypes.c_uint32, ctypes.POINTER(_RknnOutput)]
            lib.rknn_outputs_release.restype = ctypes.c_int
            lib.rknn_destroy.argtypes = [ctypes.c_uint64]
            lib.rknn_destroy.restype = ctypes.c_int
            return lib
        except OSError as exc:
            errors.append(f"{candidate}: {exc}")
    raise RuntimeError(f"无法加载 librknnrt.so: {'; '.join(errors)}")


def _read_max_soc_temp_c() -> Optional[float]:
    thermal_root = Path("/sys/class/thermal")
    if not thermal_root.is_dir():
        return None
    max_temp: Optional[float] = None
    for temp_file in thermal_root.glob("thermal_zone*/temp"):
        try:
            zone_type = (temp_file.parent / "type").read_text(encoding="utf-8", errors="ignore").strip().lower()
            if not any(k in zone_type for k in ("soc", "npu", "bigcore")):
                continue
            val = int(temp_file.read_text(encoding="utf-8", errors="ignore").strip()) / 1000.0
            if max_temp is None or val > max_temp:
                max_temp = val
        except OSError:
            continue
        except ValueError:
            continue
    return max_temp


class _RknnCoreSession:
    """Single RK3588 NPU core context, reused across tiles/frames to avoid DMA leaks."""

    def __init__(self, lib, model_bytes: bytes, core_mask: int, tile_size: int, scale: int):
        self.lib = lib
        self.core_mask = core_mask
        self.tile_size = tile_size
        self.scale = scale
        self.out_size = tile_size * scale
        self._model_buf = ctypes.create_string_buffer(model_bytes, len(model_bytes))
        self.ctx = ctypes.c_uint64(0)
        ret = lib.rknn_init(
            ctypes.byref(self.ctx),
            ctypes.cast(self._model_buf, ctypes.c_void_p),
            len(model_bytes),
            0,
            None,
        )
        if ret != 0:
            raise RuntimeError(f"rknn_init failed for core_mask={core_mask}: ret={ret}")
        ret_mask = lib.rknn_set_core_mask(self.ctx, core_mask)
        if ret_mask != 0:
            lib.rknn_destroy(self.ctx)
            self.ctx = ctypes.c_uint64(0)
            raise RuntimeError(f"rknn_set_core_mask({core_mask}) failed: ret={ret_mask}")

    def infer_tile_rgb(self, tile_rgb_uint8: np.ndarray) -> np.ndarray:
        """Run 1 fixed-size RGB uint8 tile (H, W, 3) -> RGB uint8 (H*scale, W*scale, 3)."""
        contiguous = np.ascontiguousarray(tile_rgb_uint8, dtype=np.uint8)
        inp = _RknnInput(
            index=0,
            buf=contiguous.ctypes.data,
            size=contiguous.nbytes,
            pass_through=0,
            type=RKNN_TENSOR_UINT8,
            fmt=RKNN_TENSOR_NHWC,
        )
        ret = self.lib.rknn_inputs_set(self.ctx, 1, ctypes.byref(inp))
        if ret != 0:
            raise RuntimeError(f"rknn_inputs_set failed: ret={ret}")
        ret = self.lib.rknn_run(self.ctx, None)
        if ret != 0:
            raise RuntimeError(f"rknn_run failed: ret={ret}")

        out = _RknnOutput(want_float=1, is_prealloc=0, index=0)
        ret = self.lib.rknn_outputs_get(self.ctx, 1, ctypes.byref(out), None)
        if ret != 0:
            raise RuntimeError(f"rknn_outputs_get failed: ret={ret}")
        try:
            expected_floats = 3 * self.out_size * self.out_size
            buf_type = ctypes.c_float * expected_floats
            raw = np.ctypeslib.as_array(buf_type.from_address(out.buf))
            nchw = raw.reshape((3, self.out_size, self.out_size))
            # Copy out of librknnrt buffer before releasing
            hwc = np.transpose(nchw, (1, 2, 0))
            return np.clip(hwc * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        finally:
            self.lib.rknn_outputs_release(self.ctx, 1, ctypes.byref(out))

    def close(self):
        if self.ctx.value:
            try:
                self.lib.rknn_destroy(self.ctx)
            finally:
                self.ctx = ctypes.c_uint64(0)


class RKNNUpscaler:
    """NanoPi M6 (RK3588S) NPU Super-Resolution engine using librknnrt.so (zero PyTorch)."""

    def __init__(
        self,
        model_name: str = DEFAULT_RKNN_SR_MODEL_ID,
        *,
        tile_pad: int = 16,
        models_dir: Optional[Path] = None,
        num_cores: Optional[int] = None,
        thermal_limit_c: Optional[float] = None,
    ):
        require_rknn_environment()
        spec = get_rknn_sr_model_spec(model_name)
        self.model_name = spec["model_id"]
        self.scale = int(spec["scale"])
        self.tile_size = int(spec["tile_size"])
        self.tile_pad = max(8, min(self.tile_size // 4, int(tile_pad or 16)))
        self.step = self.tile_size - 2 * self.tile_pad

        raw_cores = num_cores if num_cores is not None else int(os.getenv("RKNN_SR_CORES", "3"))
        self.num_cores = max(1, min(3, int(raw_cores)))
        raw_thermal = thermal_limit_c if thermal_limit_c is not None else float(os.getenv("RKNN_SR_THERMAL_LIMIT_C", "88"))
        self.thermal_limit_c = float(raw_thermal)
        self._last_thermal_check = 0.0

        self.model_path = ensure_rknn_sr_model(self.model_name, models_dir=models_dir)
        model_bytes = self.model_path.read_bytes()
        self._lib = _load_librknnrt()

        self._sessions: List[_RknnCoreSession] = []
        self._session_pool: "queue.Queue[_RknnCoreSession]" = queue.Queue()
        try:
            for mask in RKNN_CORE_MASKS[: self.num_cores]:
                session = _RknnCoreSession(self._lib, model_bytes, mask, self.tile_size, self.scale)
                self._sessions.append(session)
                self._session_pool.put(session)
        except Exception:
            self.close()
            raise

        self._executor = ThreadPoolExecutor(max_workers=self.num_cores, thread_name_prefix="rknn-sr")
        logger.info(
            "RKNNUpscaler ready: model=%s tile=%d pad=%d cores=%d thermal_limit=%.1fC",
            self.model_name,
            self.tile_size,
            self.tile_pad,
            self.num_cores,
            self.thermal_limit_c,
        )

    def _maybe_thermal_throttle(self):
        if self.thermal_limit_c <= 0:
            return
        now = time.monotonic()
        if now - self._last_thermal_check < 3.0:
            return
        self._last_thermal_check = now
        temp = _read_max_soc_temp_c()
        if temp is not None and temp >= self.thermal_limit_c:
            logger.info("RKNN thermal guard: %.1fC >= %.1fC, cooling 0.5s", temp, self.thermal_limit_c)
            time.sleep(0.5)

    def _infer_tile_job(self, job: Tuple[int, int, int, int, np.ndarray]):
        y0, y1, x0, x1, tile_rgb = job
        session = self._session_pool.get()
        try:
            sr_tile = session.infer_tile_rgb(tile_rgb)
            return y0, y1, x0, x1, sr_tile
        finally:
            self._session_pool.put(session)

    def enhance(self, img_bgr: np.ndarray, outscale: float = 4) -> Tuple[np.ndarray, str]:
        """Upscale BGR uint8 ndarray on RK3588 NPU and return (BGR uint8 ndarray, 'RGB')."""
        if img_bgr is None or img_bgr.ndim != 3 or img_bgr.shape[2] != 3:
            raise ValueError("Input image must be a 3-channel BGR ndarray")

        rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        out_rgb = self.enhance_rgb(rgb, outscale=outscale)
        return cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR), "RGB"

    def enhance_rgb(self, rgb: np.ndarray, outscale: float = 4) -> np.ndarray:
        """Upscale an RGB uint8 ndarray and return it in RGB order."""
        if rgb is None or rgb.ndim != 3 or rgb.shape[2] != 3:
            raise ValueError("Input image must be a 3-channel RGB ndarray")

        self._maybe_thermal_throttle()

        height, width, _ = rgb.shape

        # Pad image with reflect (or edge for very small images) so every tile is exact tile_size x tile_size
        pad_mode = "reflect" if (height > self.tile_pad and width > self.tile_pad) else "edge"
        padded_top = self.tile_pad
        padded_left = self.tile_pad
        n_rows = max(1, math.ceil(height / self.step))
        n_cols = max(1, math.ceil(width / self.step))
        needed_h = (n_rows - 1) * self.step + self.tile_size
        needed_w = (n_cols - 1) * self.step + self.tile_size
        padded_bottom = max(self.tile_pad, needed_h - height - padded_top)
        padded_right = max(self.tile_pad, needed_w - width - padded_left)

        padded = np.pad(
            rgb,
            ((padded_top, padded_bottom), (padded_left, padded_right), (0, 0)),
            mode=pad_mode,
        )

        jobs: List[Tuple[int, int, int, int, np.ndarray]] = []
        for r in range(n_rows):
            y0 = r * self.step
            y1 = min(y0 + self.step, height)
            py0 = y0
            py1 = py0 + self.tile_size
            for c in range(n_cols):
                x0 = c * self.step
                x1 = min(x0 + self.step, width)
                px0 = x0
                px1 = px0 + self.tile_size
                jobs.append((y0, y1, x0, x1, padded[py0:py1, px0:px1, :]))

        out_rgb = np.empty((height * self.scale, width * self.scale, 3), dtype=np.uint8)
        crop_pad = self.tile_pad * self.scale

        with rknn_npu_lock(f"sr:{self.model_name}"):
            if self.num_cores == 1 or len(jobs) == 1:
                results = [self._infer_tile_job(job) for job in jobs]
            else:
                results = list(self._executor.map(self._infer_tile_job, jobs))

        for y0, y1, x0, x1, sr_tile in results:
            valid_h = (y1 - y0) * self.scale
            valid_w = (x1 - x0) * self.scale
            out_rgb[
                y0 * self.scale : y1 * self.scale,
                x0 * self.scale : x1 * self.scale,
                :,
            ] = sr_tile[crop_pad : crop_pad + valid_h, crop_pad : crop_pad + valid_w, :]

        if outscale is not None and float(outscale) != float(self.scale):
            target_w = max(1, int(round(width * float(outscale))))
            target_h = max(1, int(round(height * float(outscale))))
            out_rgb = cv2.resize(out_rgb, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
        return out_rgb

    def close(self):
        executor = getattr(self, "_executor", None)
        if executor is not None:
            executor.shutdown(wait=True)
            self._executor = None
        for session in getattr(self, "_sessions", []):
            session.close()
        self._sessions = []

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
