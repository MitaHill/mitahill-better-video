import shutil
import hashlib
import os
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from app.src.Utils.ffmpeg import (
    build_rkmpp_encode_args,
    get_audio_channels,
    get_gpu_utilization,
    get_video_encoder,
    get_video_fps,
    normalize_output_codec,
    run_ffmpeg,
)
from app.src.Utils.preview_cache import set_preview_from_path
from app.src.Database import core as db
from app.src.Config import settings as config
from app.src.Notifications.events import send_event

logger = logging.getLogger("SEGMENTER")

class ProgressRecorder:
    def __init__(
        self,
        task_id,
        segment_key,
        p_base,
        p_scale,
        total_frames,
        segment_start_frame,
        total_total_frames,
        segment_index,
        segment_count,
    ):
        self.task_id = task_id
        self.segment_key = segment_key
        self.p_base = p_base
        self.p_scale = p_scale
        self.total_frames = total_frames
        self.segment_start_frame = segment_start_frame
        self.total_total_frames = total_total_frames
        self.segment_index = segment_index
        self.segment_count = segment_count
        self._last_gpu_check = 0.0
        self._last_gpu_util = None
        self._last_flush = 0.0
        self._last_emit = 0.0
        self._pending_frame = None
        self._pending_message = None

    def record(self, frame_index, message):
        self._pending_frame = frame_index
        self._pending_message = message
        now = time.time()
        if now - self._last_flush >= config.PROGRESS_FLUSH_SECONDS:
            self.flush()

    def flush(self, force=False):
        if self._pending_frame is None:
            return
        if not force and (time.time() - self._last_flush) < config.PROGRESS_FLUSH_SECONDS:
            return
        progress = self.p_base + int((self._pending_frame / self.total_frames) * self.p_scale)
        total_done = self.segment_start_frame + self._pending_frame - 1
        total_total = self.total_total_frames or self.total_frames
        db.update_task_status(self.task_id, "PROCESSING", progress, self._pending_message,
                              stage="enhance", unit_done=total_done,
                              unit_total=total_total, unit_label="帧")
        db.update_segment_progress(self.task_id, self.segment_key, self._pending_frame)
        if self._pending_message:
            logger.info(
                "Task %s [%s] %s (%s/%s)",
                self.task_id,
                self.segment_key,
                self._pending_message,
                self._pending_frame,
                self.total_frames,
            )
        self._last_flush = time.time()

    def emit_frame(self, frame_index, preview_updated=False, preview_reset=False):
        total_done = self.segment_start_frame + frame_index - 1
        total_total = self.total_total_frames or self.total_frames
        now = time.time()
        if not preview_updated and config.EVENT_FLUSH_SECONDS > 0:
            if now - self._last_emit < config.EVENT_FLUSH_SECONDS:
                return
        if now - self._last_gpu_check >= config.PROGRESS_FLUSH_SECONDS:
            self._last_gpu_util = get_gpu_utilization()
            self._last_gpu_check = now
        payload = {
            "task_id": self.task_id,
            "task_category": "enhance",
            "status": "PROCESSING",
            "stage": "enhance",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "segment_key": self.segment_key,
            "item_index": self.segment_index,
            "item_count": self.segment_count,
            "item_label": "分段" if self.segment_count else "",
            "unit_done": total_done,
            "unit_total": total_total,
            "unit_label": "帧",
            "segment_index": self.segment_index,
            "segment_count": self.segment_count,
            "segment_frame": frame_index,
            "segment_total": self.total_frames,
            "total_frame": total_done,
            "total_total": total_total,
            "progress": self.p_base + int((frame_index / self.total_frames) * self.p_scale),
            "gpu_util": self._last_gpu_util,
        }
        if preview_updated:
            payload["preview_frame"] = total_done
            if preview_reset:
                payload["preview_reset"] = True
        send_event(payload)
        self._last_emit = now


def process_video_with_model(
    input_path,
    output_path,
    upsampler,
    params,
    task_id=None,
    p_base=0,
    p_scale=100,
    segment_key=None,
    resume_from_frame=1,
    preview_original_path=None,
    preview_upscaled_path=None,
    segment_start_frame=1,
    total_total_frames=0,
    segment_index=0,
    segment_count=0,
    temp_root=None,
):
    """
    Common logic to process a video file (or segment) using a provided upsampler model.
    Handles frame extraction, model inference, and ffmpeg recombination.
    """
    logger.info(f"Processing video: {input_path.name} -> {output_path.name}")

    def atomic_copy(src, dst):
        tmp_path = dst.with_name(f".{dst.name}.tmp")
        shutil.copyfile(src, tmp_path)
        os.replace(tmp_path, dst)

    # Create temp workspace inside the run directory
    temp_dir = (temp_root or input_path.parent) / f"tmp_{input_path.stem}"
    frames_in = temp_dir / "in"
    frames_out = temp_dir / "out"
    audio_path = temp_dir / "audio.m4a"
    
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        frames_in.mkdir(parents=True, exist_ok=True)
        frames_out.mkdir(parents=True, exist_ok=True)

        # 1. Extract Audio
        if not audio_path.exists():
            try:
                run_ffmpeg(["ffmpeg", "-y", "-i", str(input_path), "-vn", "-acodec", "copy", str(audio_path)])
            except Exception:
                if get_audio_channels(input_path) > 0:
                    raise
                logger.warning(f"No audio stream copied for {input_path.name}; continuing without audio.")

        # 2. Extract Frames (align with upstream pipeline)
        if not any(frames_in.glob("f_*.jpg")):
            hwaccel = ["-hwaccel", "cuda"] if config.FFMPEG_USE_GPU else []
            cmd = [
                "ffmpeg", "-y", *hwaccel, "-i", str(input_path),
                "-vsync", "0", "-q:v", "2"
            ]
            cmd += ["-f", "image2", str(frames_in / "f_%06d.jpg")]
            fallback = None
            if hwaccel:
                fallback = ["ffmpeg", "-y", "-i", str(input_path), "-vsync", "0", "-q:v", "2"]
                fallback += ["-f", "image2", str(frames_in / "f_%06d.jpg")]
            run_ffmpeg(cmd, fallback_args=fallback)

        # 3. Inference
        frame_list = sorted(list(frames_in.glob("*.jpg")))
        total = len(frame_list)
        if total == 0:
            raise RuntimeError(f"No frames extracted for {input_path.name}")

        if resume_from_frame > 1:
            # 断点续跑只信任连续的前缀。以前只看 resume_from_frame-1 这一帧，
            # 更早的空洞会被下面的循环跳过、一路带到合帧前的校验，任务每次都在
            # 同一处失败且没有自愈路径。这里从第一个缺号处重新开始。
            existing_out = {p.name for p in frames_out.glob("f_*.jpg")}
            resume_from_frame = next(
                (
                    index
                    for index, f_path in enumerate(frame_list[:resume_from_frame - 1], start=1)
                    if f_path.name not in existing_out
                ),
                resume_from_frame,
            )

        if task_id and segment_key:
            recorder = ProgressRecorder(
                task_id,
                segment_key,
                p_base,
                p_scale,
                total,
                segment_start_frame,
                total_total_frames=total_total_frames or (segment_start_frame + total - 1),
                segment_index=segment_index,
                segment_count=segment_count,
            )
        else:
            recorder = None

        def seed_preview(frame_index):
            if not (preview_original_path and preview_upscaled_path):
                return False
            in_path = frames_in / f"f_{frame_index:06d}.jpg"
            if not in_path.exists():
                return False
            try:
                total_done = segment_start_frame + frame_index - 1
                atomic_copy(in_path, preview_original_path)
                if task_id:
                    set_preview_from_path(task_id, "original", in_path, total_done)
                out_path = frames_out / f"f_{frame_index:06d}.jpg"
                if not out_path.exists() and frame_index > 1:
                    out_path = frames_out / f"f_{frame_index - 1:06d}.jpg"
                if out_path.exists():
                    atomic_copy(out_path, preview_upscaled_path)
                    if task_id:
                        set_preview_from_path(task_id, "upscaled", out_path, total_done)
                return True
            except Exception:
                return False
        
        if resume_from_frame > 1:
            seed_index = min(resume_from_frame, total)
            if seed_index >= 1 and seed_preview(seed_index) and recorder:
                recorder.emit_frame(seed_index, preview_updated=True, preview_reset=True)

        hash_to_first = {}
        frame_hashes = []
        for i, f_path in enumerate(frame_list):
            try:
                frame_hash = hashlib.md5(f_path.read_bytes()).hexdigest()
            except Exception:
                frame_hash = None
            frame_hashes.append(frame_hash)
            if frame_hash and frame_hash not in hash_to_first:
                hash_to_first[frame_hash] = i + 1

        unique_frames = len(set(hash_to_first.values()))
        if unique_frames != total:
            logger.info(
                "Dedup scan: %s unique / %s total frames in segment %s",
                unique_frames,
                total,
                segment_key or "full",
            )

        def finish_frame(frame_index, f_path, out_f):
            preview_updated = False
            if preview_original_path and preview_upscaled_path:
                try:
                    stride = config.PREVIEW_EVERY_N_FRAMES
                    should_write = True if stride is None else (frame_index % stride == 0)
                    if should_write:
                        total_done = segment_start_frame + frame_index - 1
                        atomic_copy(f_path, preview_original_path)
                        atomic_copy(out_f, preview_upscaled_path)
                        if task_id:
                            set_preview_from_path(task_id, "original", f_path, total_done)
                            set_preview_from_path(task_id, "upscaled", out_f, total_done)
                        preview_updated = True
                except Exception:
                    pass

            if recorder:
                recorder.emit_frame(frame_index, preview_updated=preview_updated)
                recorder.record(frame_index, f"Upscaling {input_path.name}: {frame_index}/{total} frames")

        def remaining_frames():
            for i in range(max(0, resume_from_frame - 1), total):
                f_path = frame_list[i]
                first_index = hash_to_first.get(frame_hashes[i])
                src_out = None
                if first_index and first_index != i + 1:
                    src_out = frames_out / frame_list[first_index - 1].name
                yield i + 1, f_path, frames_out / f_path.name, first_index, src_out

        if getattr(upsampler, "supports_frame_pipeline", True) is True and all(
            callable(getattr(upsampler, name, None))
            for name in ("prepare_input", "infer_prepared", "save_output")
        ):
            def write_frame(frame_index, f_path, out_f, src_out, output):
                if src_out is not None:
                    atomic_copy(src_out, out_f)
                elif output is not None:
                    upsampler.save_output(output, out_f)
                finish_frame(frame_index, f_path, out_f)

            with (
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="sr-reader") as reader,
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="sr-writer") as writer,
            ):
                frames = remaining_frames()

                def prefetch_frame():
                    frame = next(frames, None)
                    if frame is None:
                        return None
                    frame_index, f_path, out_f, first_index, src_out = frame
                    prepared = None
                    if out_f.exists():
                        src_out = None
                    elif src_out is None or (first_index < resume_from_frame and not src_out.exists()):
                        src_out = None
                        prepared = reader.submit(upsampler.prepare_input, f_path)
                    return frame_index, f_path, out_f, src_out, prepared

                pending_write = None
                try:
                    frame = prefetch_frame()
                    while frame is not None:
                        frame_index, f_path, out_f, src_out, prepared = frame
                        frame = prefetch_frame()
                        output = upsampler.infer_prepared(prepared.result(), params["upscale"]) if prepared else None

                        # 上一帧写盘可以与本帧推理重叠。提交新写入前等待，
                        # 让去重拷贝只读取已完成写盘的源帧。
                        if pending_write is not None:
                            previous_write, pending_write = pending_write, None
                            previous_write.result()
                        pending_write = writer.submit(write_frame, frame_index, f_path, out_f, src_out, output)
                        del prepared, output
                finally:
                    if pending_write is not None:
                        pending_write.result()
        else:
            for frame_index, f_path, out_f, _, src_out in remaining_frames():
                if not out_f.exists():
                    if src_out is not None and src_out.exists():
                        shutil.copyfile(src_out, out_f)
                    else:
                        upsampler.enhance_to_file(f_path, out_f, params['upscale'])
                finish_frame(frame_index, f_path, out_f)

        if recorder:
            recorder.record(total, f"Upscaling {input_path.name}: {total}/{total} frames")
            recorder.flush(force=True)

        # 合帧用 f_%06d.jpg + -start_number 1，缺号处 ffmpeg 会直接停下，
        # 产出一个被截断的视频。这里逐个核对抽出来的帧都有对应输出：只比总数
        # 的话，frames_out 里的残留文件会把空洞补平，也会报出负数的缺帧数。
        done_names = {p.name for p in frames_out.glob("f_*.jpg")}
        missing = [f_path.name for f_path in frame_list if f_path.name not in done_names]
        if missing:
            raise RuntimeError(
                f"Upscaled frames incomplete for {input_path.name}: "
                f"{total - len(missing)}/{total} ({len(missing)} missing, first {missing[0]})"
            )

        # 4. Recombine
        fps = get_video_fps(input_path)
        cmd = [
            "ffmpeg", "-y", "-framerate", str(fps), "-start_number", "1",
            "-i", str(frames_out / "f_%06d.jpg")
        ]
        
        if audio_path.exists() and params.get('keep_audio', True):
            cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0?", "-c:a", "copy"]
        
        output_codec = normalize_output_codec(params.get("output_codec"))
        if not output_codec:
            if config.TRANSCRIPTION_LITE:
                raise RuntimeError("No available RKMPP hardware FFmpeg encoder (check /dev/mpp_service and jellyfin-ffmpeg).")
            raise RuntimeError("No available NVIDIA FFmpeg encoder.")
        crf = params.get("crf", 18)
        if config.TRANSCRIPTION_LITE:
            rkmpp_cmd = cmd + build_rkmpp_encode_args(output_codec, crf) + [str(output_path)]
            run_ffmpeg(rkmpp_cmd)
        elif config.FFMPEG_USE_GPU:
            nvenc_cmd = cmd + [
                "-c:v", get_video_encoder(output_codec, prefer_gpu=True), "-preset", "p4", "-rc:v", "vbr",
                "-cq:v", str(crf), "-b:v", "0", "-pix_fmt", "yuv420p",
                str(output_path)
            ]
            fallback_cmd = cmd + [
                "-c:v", get_video_encoder(output_codec, prefer_gpu=False), "-crf", str(crf), "-pix_fmt", "yuv420p",
                str(output_path)
            ]
            run_ffmpeg(nvenc_cmd, fallback_args=fallback_cmd)
        else:
            cmd += ["-c:v", get_video_encoder(output_codec, prefer_gpu=False), "-crf", str(crf), "-pix_fmt", "yuv420p", str(output_path)]
            run_ffmpeg(cmd)

    finally:
        pass

def process_segment(input_path, output_path, params, weights_dir, task_id, progress_base, progress_scale):
    """
    Deprecated or Compatibility Wrapper. 
    In the new architecture, the processor should manage the upsampler lifecycle.
    """
    # This is a fallback if someone calls the old signature.
    # It's better to avoid building model here.
    from .upscaler import build_model
    upsampler = build_model(
        params['model_name'], params['upscale'], params['tile'], params['tile_pad'],
        params['fp16'], weights_dir, params.get('denoise_strength')
    )
    process_video_with_model(input_path, output_path, upsampler, params, task_id, progress_base, progress_scale)
