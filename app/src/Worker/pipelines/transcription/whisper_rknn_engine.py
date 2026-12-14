import json
import logging
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable, Dict, List, Optional

from app.src.Config import settings as config
from app.src.Data.transcription_models import RKNN_WHISPER_MODELS, get_default_whisper_model_id
from app.src.Services.rknn_lock import rknn_npu_lock
from app.src.Services.rknn_probe import require_rknn_environment

_WHISPER_ROOT = Path("/workspace/storage/models/transcription/whisper")
_PROGRESS_RE = re.compile(r"progress\s*=\s*(\d{1,3})%")

logger = logging.getLogger("TRANSCRIBE_RKNN_ENGINE")


def _probe_wav_duration_sec(wav_path: Path) -> float:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 16000
            return max(float(frames) / float(rate), 0.01)
    except Exception:
        return 1.0


def _ensure_pcm16_wav(media_path: Path, work_dir: Path) -> Path:
    wav_path = work_dir / "input_16k.wav"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0 or not wav_path.is_file():
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"FFmpeg 音频转 WAV 失败: {detail or result.returncode}")
    return wav_path


def _parse_whisper_cpp_json(json_path: Path) -> List[Dict]:
    if not json_path.is_file():
        raise RuntimeError(f"whisper-cli 未生成 JSON 输出: {json_path}")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    segments = []
    for item in payload.get("transcription") or []:
        offsets = item.get("offsets") or {}
        start_ms = float(offsets.get("from") or 0.0)
        end_ms = float(offsets.get("to") or start_ms)
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        segments.append(
            {
                "start": round(start_ms / 1000.0, 3),
                "end": round(max(end_ms, start_ms) / 1000.0, 3),
                "text": text,
            }
        )
    return segments


def _rknn_backend_activated(stderr_lines: List[str]) -> bool:
    joined = "\n".join(stderr_lines).lower()
    return "using rocket backend" in joined or "rk3588 npu" in joined


class WhisperRknnEngine:
    """NanoPi M6 RKNN NPU 专用 Whisper 引擎（快速失败，严禁回退 CPU）。"""

    def __init__(self, *, cli_bin: Optional[str] = None, backend_path: Optional[str] = None, threads: Optional[int] = None):
        self._cli_bin = cli_bin or config.WHISPER_CPP_BIN
        self._backend_path = backend_path or config.WHISPER_RKNN_BACKEND_PATH
        self._threads = int(threads or config.WHISPER_CPP_THREADS or 4)
        _WHISPER_ROOT.mkdir(parents=True, exist_ok=True)

    def _model_file(self, model_name: str) -> Path:
        safe_model = str(model_name or get_default_whisper_model_id()).strip().lower()
        model_info = RKNN_WHISPER_MODELS.get(safe_model)
        if not model_info:
            raise RuntimeError(f"Unsupported RKNN Whisper model: {safe_model}")
        model_file = _WHISPER_ROOT / safe_model / model_info["file"]
        if not model_file.is_file():
            raise RuntimeError(f"Whisper model not downloaded: {safe_model} (missing: {model_info['file']})")
        return model_file

    def _ensure_runtime_ready(self):
        require_rknn_environment()
        if not Path(self._cli_bin).is_file():
            raise RuntimeError(f"未找到 whisper-cli 可执行文件: {self._cli_bin}")
        if not Path(self._backend_path).is_file():
            raise RuntimeError(f"未找到 RKNN NPU 后端库（禁止回退 CPU）: {self._backend_path}")

    def finalize_task(self):
        return None

    def transcribe(
        self,
        media_path,
        *,
        backend="whisper",
        model_name=None,
        language="auto",
        temperature=0.0,
        beam_size=5,
        best_of=5,
        task_id="",
        progress_callback: Callable[[float, float], None] = None,
    ):
        safe_backend = str(backend or "whisper").strip().lower()
        if safe_backend != "whisper":
            raise ValueError(f"unsupported transcription backend: {safe_backend}")

        self._ensure_runtime_ready()
        model_file = self._model_file(model_name or get_default_whisper_model_id())

        with tempfile.TemporaryDirectory(prefix="whisper_rknn_") as tmp_dir:
            work_dir = Path(tmp_dir)
            wav_path = _ensure_pcm16_wav(Path(media_path), work_dir)
            duration = _probe_wav_duration_sec(wav_path)
            out_prefix = work_dir / "transcript"

            lang = str(language or "auto").strip().lower() or "auto"
            cmd = [
                self._cli_bin,
                "-m",
                str(model_file),
                "-f",
                str(wav_path),
                "-oj",
                "-of",
                str(out_prefix),
                "-pp",
                "-t",
                str(max(1, self._threads)),
                "-l",
                lang,
                "-tp",
                str(max(0.0, float(temperature or 0.0))),
                "-bs",
                str(max(1, int(beam_size or 1))),
                "-bo",
                str(max(1, int(best_of or 1))),
            ]

            env = os.environ.copy()
            env["GGML_BACKEND_PATH"] = self._backend_path
            env.setdefault("ROCKET_QUANT_RESIDENT", "auto")

            logger.info("Running RKNN Whisper: model=%s threads=%d backend=%s", model_file.name, self._threads, self._backend_path)
            stdout_path = work_dir / "whisper_stdout.log"
            stderr_lines: List[str] = []
            # stdout 重定向到临时文件，避免长视频识别时 stdout 写满管道缓冲区导致与 stderr 读取互相阻塞死锁
            with rknn_npu_lock(f"whisper:{task_id or model_file.stem}"):
                with stdout_path.open("w+", encoding="utf-8", errors="replace") as stdout_file:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=stdout_file,
                        stderr=subprocess.PIPE,
                        text=True,
                        bufsize=1,
                        env=env,
                        cwd=str(Path(self._backend_path).parent),
                    )

                    try:
                        for line in proc.stderr or []:
                            text = line.rstrip("\r\n")
                            if text:
                                stderr_lines.append(text)
                            match = _PROGRESS_RE.search(text)
                            if match and progress_callback:
                                pct = max(0.0, min(100.0, float(match.group(1))))
                                progress_callback(duration * (pct / 100.0), duration)
                        code = proc.wait()
                    finally:
                        if proc.stderr:
                            proc.stderr.close()

            if code != 0:
                stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.is_file() else ""
                tail = "\n".join(stderr_lines[-20:]) or stdout_text.strip()[-500:]
                raise RuntimeError(f"RKNN Whisper 执行失败 (exit={code}): {tail}")

            if not _rknn_backend_activated(stderr_lines):
                tail = "\n".join(stderr_lines[-15:])
                raise RuntimeError(f"RKNN NPU 后端未激活，拒绝回退到 CPU: {tail}")

            segments = _parse_whisper_cpp_json(Path(f"{out_prefix}.json"))
            if progress_callback:
                progress_callback(duration, duration)
            return {"segments": segments}


ENGINE = WhisperRknnEngine()
