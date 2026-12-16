import subprocess
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger("FFMPEG")

_DTS_ERROR_RE = re.compile(
    r"non monotonically increasing dts to muxer in stream\s+(\d+)\s*:\s*([0-9]+\s*>=\s*[0-9]+)",
    re.IGNORECASE,
)
_STREAM_KIND_RE = re.compile(r"Stream\s+#\d+:(\d+)(?:\([^)]*\))?:\s*(Video|Audio|Subtitle)\b", re.IGNORECASE)
_STREAM_KIND_LABELS = {"video": "视频流", "audio": "音频流", "subtitle": "字幕流"}
_NOISE_LINE_RE = re.compile(
    r"^(?:ffmpeg version|built with|configuration:|lib\w+\s+\d+|Input #|Output #|"
    r"Metadata:|Duration:|Stream #|Press \[q\]|frame=\s*\d+|video:\d+|size=|Stream mapping:)",
    re.IGNORECASE,
)


def format_ffmpeg_error(stderr):
    """将 FFmpeg 原始 stderr 转为面向用户的简明中文说明（不改变失败行为）。"""
    text = (stderr or "").strip()
    if not text:
        return "媒体处理失败（FFmpeg 异常退出，未返回错误详情）。"

    dts_match = _DTS_ERROR_RE.search(text)
    if dts_match:
        stream_idx, dts_detail = dts_match.group(1), dts_match.group(2)
        stream_kinds = {m.group(1): m.group(2).lower() for m in _STREAM_KIND_RE.finditer(text)}
        kind_label = _STREAM_KIND_LABELS.get(stream_kinds.get(stream_idx, ""))
        stream_desc = f"{kind_label}（流 #{stream_idx}）" if kind_label else f"流 #{stream_idx}"
        return (
            f"源媒体时间戳异常：{stream_desc}存在非单调递增的 DTS（{dts_detail}），"
            "无法直接无损分段封装。请先修复源视频时间戳或重新封装后再重试。"
        )

    lower = text.lower()
    if "invalid data found when processing input" in lower or "moov atom not found" in lower:
        return "源媒体文件损坏或封装不完整，FFmpeg 无法解析有效音视频数据。"
    if "no space left on device" in lower:
        return "磁盘空间不足，无法写入媒体输出文件，请清理存储空间后重试。"
    if "permission denied" in lower:
        return "无权读取或写入媒体文件，请检查文件权限设置。"
    if "unknown encoder" in lower or "unsupported codec" in lower:
        return "当前环境不支持所需的音视频编码器，请检查编码参数或硬件加速支持。"

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    meaningful = [line for line in lines if not _NOISE_LINE_RE.match(line)]
    summary = "；".join((meaningful or lines)[-2:])
    if len(summary) > 220:
        summary = summary[:217] + "..."
    return f"媒体处理失败：{summary}"


class FFmpegError(RuntimeError):
    def __init__(self, returncode, stderr, log_path):
        self.returncode = returncode
        self.stderr = stderr
        self.log_path = log_path
        super().__init__(format_ffmpeg_error(stderr))


def _write_ffmpeg_stderr(stderr_text):
    logs_dir = Path("/workspace/storage/logs/ffmpeg_stderr")
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = logs_dir / f"{stamp}-{uuid4().hex[:8]}.log"
    log_path.write_text(stderr_text or "", encoding="utf-8")
    return log_path


def run_ffmpeg(args, fallback_args=None):
    """Run ffmpeg and raise error on failure."""
    logger.info("Running: %s", " ".join(args))
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 and fallback_args:
        logger.warning("ffmpeg failed, retrying without HWAccel.")
        logger.info("Fallback: %s", " ".join(fallback_args))
        proc = subprocess.run(fallback_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        stderr_text = proc.stderr or ""
        log_path = _write_ffmpeg_stderr(stderr_text)
        tail_lines = stderr_text.strip().splitlines()[-20:]
        tail_text = "\n".join(tail_lines)
        logger.error("ffmpeg failed (last 20 lines):\n%s", tail_text)
        logger.error("Full ffmpeg stderr archived at %s", log_path)
        raise FFmpegError(proc.returncode, stderr_text, log_path)

def get_video_codec(file_path):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return result.stdout.strip().lower()

def get_video_duration(file_path):
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        return float(result.stdout.strip())
    except:
        return 0.0

def get_video_fps(file_path):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate", "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        raw = result.stdout.strip()
        if '/' in raw:
            num, den = raw.split('/')
            return float(num) / float(den)
        return float(raw)
    except:
        return 30.0

def get_video_total_frames(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=nb_frames,avg_frame_rate:format=duration",
        "-of", "json", str(file_path)
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        payload = json.loads(result.stdout.strip() or "{}")
        stream = (payload.get("streams") or [{}])[0]
        nb_frames = stream.get("nb_frames")
        if nb_frames and str(nb_frames).isdigit():
            return int(nb_frames)
        avg_rate = stream.get("avg_frame_rate", "0/1")
        if "/" in avg_rate:
            num, den = avg_rate.split("/")
            fps = float(num) / float(den) if float(den) else 0.0
        else:
            fps = float(avg_rate)
        duration = float((payload.get("format") or {}).get("duration", 0.0))
        if fps > 0 and duration > 0:
            return max(1, int(round(fps * duration)))
    except Exception:
        pass
    return 0


def get_audio_channels(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=channels",
        "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        return int(result.stdout.strip())
    except Exception:
        return 0

def get_gpu_utilization():
    try:
        result = subprocess.run(
            ["nvidia-smi", "dmon", "-s", "u", "-c", "1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lines = [ln for ln in result.stdout.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if lines:
            last = lines[-1].split()
            numeric = [int(n) for n in last if n.isdigit()]
            if len(numeric) >= 2:
                return max(numeric[1:4]) if len(numeric) >= 4 else max(numeric[1:])
    except Exception:
        pass
    try:
        from app.src.Services.gpu_sampler_service import read_rknn_npu_utilization

        return read_rknn_npu_utilization()
    except Exception:
        return None


_CODEC_ENCODERS = {
    "h264": ("h264_nvenc", "libx264"),
    "h265": ("hevc_nvenc", "libx265"),
    "av1": ("av1_nvenc", "libaom-av1"),
}

_RKMPP_ENCODERS = {
    "h264": "h264_rkmpp",
    "h265": "hevc_rkmpp",
}


_ENCODERS_CACHE = None
_ENCODER_USABLE_CACHE = {}


def _is_rkmpp_mode():
    return os.getenv("BETTERVIDEO_TRANSCRIPTION_LITE", "").strip().lower() in {"1", "true", "yes", "on"}


def reset_ffmpeg_encoders_cache():
    """清掉进程内的编码器探测缓存（供测试使用）。"""
    global _ENCODERS_CACHE
    _ENCODERS_CACHE = None
    _ENCODER_USABLE_CACHE.clear()


def get_ffmpeg_encoders():
    # 编码器在容器生命周期内不会变，但这个函数处在任务提交和合帧路径上，
    # 不缓存就会每次 fork 一个 ffmpeg。只缓存探测出编码器的结果：
    # 异常和空结果都算探测没成功，写进缓存会让一次瞬时失败把整个进程
    # 永久卡在"没有可用编码器"。
    global _ENCODERS_CACHE
    if _ENCODERS_CACHE:
        return _ENCODERS_CACHE
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
    except Exception:
        return frozenset()
    text = f"{result.stdout}\n{result.stderr}"
    known = {encoder for pair in _CODEC_ENCODERS.values() for encoder in pair} | set(_RKMPP_ENCODERS.values())
    found = frozenset(
        name for name in {item for line in text.splitlines() for item in line.split()} if name in known
    )
    if not found:
        # ffmpeg 正常退出但一个已知编码器都没解析出来，多半是这次探测本身出了问题。
        return found
    _ENCODERS_CACHE = found
    return _ENCODERS_CACHE


def _can_use_encoder(encoder):
    # 和上面同一个道理：只缓存"能用"。编码器不可用既可能是真的不支持，
    # 也可能是 NVENC 会话被占满、驱动抖动这类瞬时失败，缓存下来就再也
    # 恢复不了，上层的 normalize_output_codec 会一直返回 None。
    cached = _ENCODER_USABLE_CACHE.get(encoder)
    if cached:
        return True
    extra_args = ["-rc_mode", "CQP", "-qp_init", "18", "-pix_fmt", "nv12"] if encoder.endswith("_rkmpp") else []
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=size=640x360:rate=1",
                "-frames:v", "1", "-c:v", encoder, *extra_args, "-f", "null", "-"
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
    except Exception:
        return False
    if result.returncode != 0:
        logger.info("FFmpeg encoder unavailable: %s (%s)", encoder, (result.stderr or "").strip())
        return False
    _ENCODER_USABLE_CACHE[encoder] = True
    return True


def get_available_output_codecs():
    encoders = get_ffmpeg_encoders()
    if _is_rkmpp_mode():
        # NanoPi M6 模式仅允许 RKMPP 硬件编码器，不回退 CPU 软编码，不可用时快速失败。
        return [
            codec
            for codec, rkmpp_encoder in _RKMPP_ENCODERS.items()
            if rkmpp_encoder in encoders and _can_use_encoder(rkmpp_encoder)
        ]
    return [
        codec
        for codec, (gpu_encoder, _cpu_encoder) in _CODEC_ENCODERS.items()
        if gpu_encoder in encoders and _can_use_encoder(gpu_encoder)
    ]


def normalize_output_codec(value):
    codec = (value or "h264").lower()
    if codec == "hevc":
        codec = "h265"
    available = get_available_output_codecs()
    if not available:
        return None
    return codec if codec in available else available[0]


def get_video_encoder(codec, prefer_gpu=True):
    normalized = "h265" if codec == "hevc" else (codec or "h264")
    if _is_rkmpp_mode():
        rkmpp_encoder = _RKMPP_ENCODERS.get(normalized)
        if not rkmpp_encoder:
            raise RuntimeError(f"RKMPP 硬件编码不支持输出格式 '{normalized}'（不回退 CPU 软编码）。")
        return rkmpp_encoder
    gpu_encoder, cpu_encoder = _CODEC_ENCODERS.get(normalized, _CODEC_ENCODERS["h264"])
    return gpu_encoder if prefer_gpu else cpu_encoder


def build_rkmpp_encode_args(codec, crf=18):
    encoder = get_video_encoder(codec, prefer_gpu=True)
    if not encoder.endswith("_rkmpp"):
        raise RuntimeError(f"期望 RKMPP 硬件编码器，实际得到 '{encoder}'。")
    safe_qp = max(10, min(51, int(crf if crf is not None else 18)))
    return ["-c:v", encoder, "-rc_mode", "CQP", "-qp_init", str(safe_qp), "-pix_fmt", "nv12"]
