import datetime
import glob
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

from app.src.Database import gpu_metrics as db_gpu

logger = logging.getLogger("GPU_METRICS")

_RKNPU_DEBUG_LOAD_CANDIDATES = (
    Path("/run/rknpu/load"),
    Path("/sys/kernel/debug/rknpu/load"),
)
_CORE_LOAD_RE = re.compile(r"Core\s*(\d+)\s*:\s*(\d+(?:\.\d+)?)\s*%", re.IGNORECASE)
_DEVFREQ_LOAD_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)@")


def _is_readable_file(path: Optional[Path]) -> bool:
    if path is None:
        return False
    try:
        return path.is_file() and os.access(path, os.R_OK)
    except OSError:
        return False


def _find_rknpu_debug_load_path() -> Optional[Path]:
    env_path = os.getenv("RKNN_NPU_LOAD_PATH", "").strip()
    candidates = [Path(env_path)] if env_path else []
    candidates.extend(_RKNPU_DEBUG_LOAD_CANDIDATES)
    for path in candidates:
        if _is_readable_file(path):
            return path
    return None


def _find_rknpu_devfreq_load_path() -> Optional[Path]:
    for pattern in ("/sys/class/devfreq/*npu*/load", "/sys/class/devfreq/*fdab*/load"):
        matches = sorted(glob.glob(pattern))
        for match in matches:
            path = Path(match)
            if _is_readable_file(path):
                return path
    return None


def _read_npu_temperature_c() -> float:
    fallback_temp = 0.0
    for zone_dir in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
        zone = Path(zone_dir)
        try:
            zone_type = (zone / "type").read_text(encoding="utf-8").strip().lower()
            raw_temp = float((zone / "temp").read_text(encoding="utf-8").strip())
        except Exception:
            continue
        temp_c = raw_temp / 1000.0 if raw_temp > 200.0 else raw_temp
        if "npu" in zone_type:
            return round(temp_c, 1)
        if fallback_temp == 0.0 and ("soc" in zone_type or "bigcore" in zone_type):
            fallback_temp = round(temp_c, 1)
    return fallback_temp


def parse_rknpu_debug_load(text: str, temperature_c: float = 0.0) -> List[Dict]:
    rows = []
    for match in _CORE_LOAD_RE.finditer(text or ""):
        core_idx = _safe_int(match.group(1))
        util = max(0.0, min(100.0, _safe_float(match.group(2))))
        rows.append(
            {
                "gpu_index": core_idx,
                "gpu_name": f"NPU Core {core_idx}",
                "utilization_gpu": util,
                "utilization_mem": 0.0,
                "memory_used_mb": 0.0,
                "memory_total_mb": 0.0,
                "temperature_c": float(temperature_c),
            }
        )
    return rows


def parse_rknpu_devfreq_load(text: str, temperature_c: float = 0.0) -> List[Dict]:
    match = _DEVFREQ_LOAD_RE.match(text or "")
    if not match:
        return []
    util = max(0.0, min(100.0, _safe_float(match.group(1))))
    return [
        {
            "gpu_index": 0,
            "gpu_name": "RK3588 NPU",
            "utilization_gpu": util,
            "utilization_mem": 0.0,
            "memory_used_mb": 0.0,
            "memory_total_mb": 0.0,
            "temperature_c": float(temperature_c),
        }
    ]


def read_rknn_npu_rows(
    debug_load_path: Optional[Path] = None,
    devfreq_load_path: Optional[Path] = None,
) -> List[Dict]:
    temp_c = _read_npu_temperature_c()
    resolved_debug = debug_load_path if debug_load_path is not None else _find_rknpu_debug_load_path()
    if _is_readable_file(resolved_debug):
        try:
            text = resolved_debug.read_text(encoding="utf-8", errors="ignore")
            rows = parse_rknpu_debug_load(text, temperature_c=temp_c)
            if rows:
                return rows
        except Exception:
            pass

    devfreq_path = devfreq_load_path if devfreq_load_path is not None else _find_rknpu_devfreq_load_path()
    if _is_readable_file(devfreq_path):
        try:
            text = devfreq_path.read_text(encoding="utf-8", errors="ignore")
            return parse_rknpu_devfreq_load(text, temperature_c=temp_c)
        except Exception:
            pass
    return []


def read_rknn_npu_utilization() -> Optional[int]:
    rows = read_rknn_npu_rows()
    if not rows:
        return None
    avg = sum(float(row.get("utilization_gpu") or 0.0) for row in rows) / len(rows)
    return int(round(max(0.0, min(100.0, avg))))


def has_rknn_npu_metrics() -> bool:
    return _find_rknpu_debug_load_path() is not None or _find_rknpu_devfreq_load_path() is not None


class GpuSamplerService:
    def __init__(
        self,
        interval_sec: float = 1.0,
        retention_hours: int = 24,
        on_sample: Optional[Callable[[List[Dict], str], None]] = None,
    ):
        self._interval_sec = max(float(interval_sec or 1.0), 0.5)
        self._retention_hours = max(int(retention_hours or 24), 1)
        self._on_sample = on_sample
        self._backend = None
        self._thread = None
        self._stop_event = threading.Event()
        self._sample_count = 0

    def set_on_sample(self, callback: Optional[Callable[[List[Dict], str], None]]):
        self._on_sample = callback

    def _detect_backend(self) -> Optional[str]:
        if shutil.which("nvidia-smi"):
            return "nvidia"
        if has_rknn_npu_metrics():
            return "rknn"
        return None

    def start(self):
        if self.is_running():
            return
        self._backend = self._detect_backend()
        if not self._backend:
            logger.warning("No nvidia-smi or RKNN NPU sysfs found; accelerator metrics sampler disabled.")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="gpu-sampler", daemon=True)
        self._thread.start()
        logger.info(
            "Accelerator metrics sampler started (backend=%s, interval=%.1fs)",
            self._backend,
            self._interval_sec,
        )

    def stop(self):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        logger.info("Accelerator metrics sampler stopped")

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def status(self):
        return "running" if self.is_running() else "stopped"

    def _run_loop(self):
        while not self._stop_event.is_set():
            try:
                rows = self._read_rows()
                if rows:
                    collected_at = datetime.datetime.now().isoformat()
                    db_gpu.insert_gpu_samples(rows)
                    self._sample_count += 1
                    if self._sample_count % 60 == 0:
                        db_gpu.prune_old_samples(self._retention_hours)
                    if self._on_sample is not None:
                        try:
                            self._on_sample(rows, collected_at)
                        except Exception as emit_exc:
                            logger.debug("Accelerator sample callback failed: %s", emit_exc)
            except Exception as exc:
                logger.warning("Accelerator sample failed: %s", exc)
            self._stop_event.wait(self._interval_sec)

    def _read_rows(self) -> List[Dict]:
        if self._backend == "rknn":
            return read_rknn_npu_rows()
        return self._read_gpu_rows()

    def _read_gpu_rows(self) -> List[Dict]:
        cmd = [
            "nvidia-smi",
            "--query-gpu=index,name,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=2.5)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"nvidia-smi failed: {proc.returncode}")

        rows = []
        for line in (proc.stdout or "").splitlines():
            raw = [part.strip() for part in line.split(",")]
            if len(raw) < 7:
                continue
            rows.append(
                {
                    "gpu_index": _safe_int(raw[0]),
                    "gpu_name": raw[1],
                    "utilization_gpu": _safe_float(raw[2]),
                    "utilization_mem": _safe_float(raw[3]),
                    "memory_used_mb": _safe_float(raw[4]),
                    "memory_total_mb": _safe_float(raw[5]),
                    "temperature_c": _safe_float(raw[6]),
                }
            )
        return rows


def _safe_int(value, default=0):
    try:
        return int(str(value).strip())
    except Exception:
        return int(default)


def _safe_float(value, default=0.0):
    try:
        return float(str(value).strip())
    except Exception:
        return float(default)
