import json
import shutil
import logging
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image
import numpy as np

from app.src.Database import core as db
from app.src.Config import settings as config
from app.src.Utils.ffmpeg import (
    build_rkmpp_encode_args,
    run_ffmpeg,
    get_video_duration,
    get_video_total_frames,
    get_video_fps,
    get_video_encoder,
    normalize_output_codec,
)
from app.src.Utils.preview_cache import set_preview_from_path, clear_task as clear_preview_cache
from app.src.Utils.media_items import task_run_directory
from app.src.Media.segmenter import enhance_progress, process_video_with_model
from app.src.Media.upscaler import build_model
from app.src.Notifications.events import send_event
from .preview import generate_previews

logger = logging.getLogger("PROCESSOR")


def _estimate_frames(path):
    frames = get_video_total_frames(path)
    if frames > 0:
        return frames
    return max(1, round(get_video_duration(path) * get_video_fps(path)))


def process_enhancement_task(task):
    task_id = task['task_id']
    logger.info(f"=== Starting Task Processor: {task_id} ===")

    def report(progress, message, stage, done=0, total=0, **extra):
        units = {"unit_done": done, "unit_total": total, "unit_label": "帧"} if total else {}
        db.update_task_status(task_id, "PROCESSING", progress, message, stage=stage, **units)
        send_event(
            {
                "task_id": task_id,
                "task_category": "enhance",
                "status": "PROCESSING",
                "progress": progress,
                "message": message,
                "stage": stage,
                **units,
                **extra,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    try:
        report(0, "正在初始化", "prepare")
        params = json.loads(task['task_params'])
        video_info = json.loads(task.get('video_info') or "{}")
        output_root = Path("/workspace/storage/output")
        run_dir = task_run_directory(output_root, task_id, params)
        results_dir = run_dir / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        weights_dir = Path("/workspace/app/models/video")
        logger.info("Task %s started (%s)", task_id, params.get("input_type"))
        
        input_path = Path(
            params.get("upload_path")
            or video_info.get("upload_path")
            or (run_dir / params['filename'])
        )
        if not input_path.exists():
            raise FileNotFoundError(f"Input missing: {params['filename']}")

        is_video = params['input_type'] == 'Video'
        report(1 if is_video else 5, "正在加载模型", "prepare")
        upsampler = build_model(
            params['model_name'], params['upscale'], params['tile'],
            params.get('tile_pad', 10), params.get('fp16', True),
            weights_dir, params.get('denoise_strength', 0.5)
        )
        logger.info("Model loaded: %s", params.get("model_name"))

        if is_video:
            out_name = f"sr_{input_path.stem}.mp4"

            generate_previews(input_path, run_dir, upsampler, params['upscale'])
            if run_dir.joinpath("preview_original.jpg").exists():
                set_preview_from_path(task_id, "original", run_dir / "preview_original.jpg", 1)
            if run_dir.joinpath("preview_upscaled.jpg").exists():
                set_preview_from_path(task_id, "upscaled", run_dir / "preview_upscaled.jpg", 1)
            logger.info("Preview generation completed.")
            report(1, "预览已就绪", "prepare", preview_frame=1, preview_reset=True)

            duration = get_video_duration(input_path)
            split = duration > config.SEGMENT_TIME_SECONDS
            if split:
                report(2, "正在分割视频", "prepare")
                logger.info("Segmenting video: %.2fs per segment", config.SEGMENT_TIME_SECONDS)
                segments_dir = run_dir / "segments"
                segments_dir.mkdir(exist_ok=True)
                
                segs = sorted([p for p in segments_dir.glob("seg_*.mp4") if not p.stem.endswith("_sr")])
                if not segs:
                    run_ffmpeg([
                        "ffmpeg", "-y", "-i", str(input_path), "-c", "copy", "-map", "0",
                        "-segment_time", str(config.SEGMENT_TIME_SECONDS), "-f", "segment",
                        "-reset_timestamps", "1", str(segments_dir / "seg_%03d.mp4")
                    ])
                
                segs = sorted([p for p in segments_dir.glob("seg_*.mp4") if not p.stem.endswith("_sr")])
                if not segs:
                    raise RuntimeError("Video split produced no segments.")
            else:
                segs = [input_path]

            # 先探测所有段，抽帧后逐段用实测值替换。未处理的段不参与已完成帧偏移。
            estimates = [_estimate_frames(path) for path in segs]
            remaining = sum(estimates)
            count = len(segs)
            db.upsert_task_progress(task_id, remaining, count)
            cumulative = 0
            progress = 2
            concat_entries = []
            for index, (path, estimate) in enumerate(zip(segs, estimates), 1):
                remaining -= estimate
                start_frame = cumulative + 1
                if split:
                    start_sec = int((index - 1) * config.SEGMENT_TIME_SECONDS)
                    end_sec = int(min(duration, index * config.SEGMENT_TIME_SECONDS))
                    segment_key = f"seg_{start_sec}_{end_sec}"
                    output_path = segments_dir / f"{path.stem}_sr.mp4"
                    concat_entries.append(f"file 'segments/{output_path.name}'\n")
                else:
                    segment_key = f"full_1_{estimate}"
                    output_path = results_dir / out_name

                saved = db.get_segment_progress(task_id, segment_key)
                if split and not saved:
                    legacy_key = f"seg_{start_frame}_{cumulative + estimate}"
                    saved = db.get_segment_progress(task_id, legacy_key)
                    if saved:
                        segment_key = legacy_key
                last_done = (saved or {}).get("last_done_frame") or 0
                saved_total = (saved or {}).get("total_frames") or estimate
                if (last_done >= saved_total and output_path.is_file()
                        and get_video_total_frames(output_path) == last_done):
                    actual = last_done
                    db.upsert_segment(task_id, segment_key, index, start_frame, cumulative + actual, actual)
                    db.upsert_task_progress(task_id, cumulative + actual + remaining, count)
                else:
                    message = f"正在抽取分段 {index}/{count} 的帧" if split else "正在抽取视频帧"
                    report(progress, message, "prepare", cumulative, cumulative + estimate + remaining,
                           segment_index=index, segment_count=count)
                    actual = process_video_with_model(
                        path, output_path, upsampler, params, task_id,
                        segment_key=segment_key,
                        resume_from_frame=max(1, last_done - 2),
                        preview_original_path=run_dir / "preview_original.jpg",
                        preview_upscaled_path=run_dir / "preview_upscaled.jpg",
                        segment_start_frame=start_frame,
                        segment_index=index,
                        segment_count=count,
                        temp_root=run_dir if not split and params.get("_workflow_attempt") else None,
                        future_frames=remaining,
                        progress_floor=progress,
                    )
                cumulative += actual
                progress = enhance_progress(cumulative, cumulative + remaining, progress)

            if split:
                concat_list = run_dir / "concat_list.txt"
                concat_list.write_text("".join(concat_entries))
                report(98, "正在合并分段", "merge", cumulative, cumulative)
                output_codec = normalize_output_codec(params.get("output_codec"))
                if not output_codec:
                    if config.TRANSCRIPTION_LITE:
                        raise RuntimeError("No available RKMPP hardware FFmpeg encoder (check /dev/mpp_service and jellyfin-ffmpeg).")
                    raise RuntimeError("No available NVIDIA FFmpeg encoder.")
                crf = params.get("crf", 18)
                if config.TRANSCRIPTION_LITE:
                    logger.info("Merging %s segments with RKMPP hardware encoder.", len(segs))
                    rkmpp_cmd = [
                        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                        *build_rkmpp_encode_args(output_codec, crf),
                        "-c:a", "copy",
                        str(results_dir / out_name),
                    ]
                    run_ffmpeg(rkmpp_cmd)
                else:
                    logger.info("Merging %s segments with NVENC.", len(segs))
                    nvenc_cmd = [
                        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                        "-c:v", get_video_encoder(output_codec, prefer_gpu=True), "-preset", "p4", "-rc:v", "vbr",
                        "-cq:v", str(crf), "-b:v", "0", "-pix_fmt", "yuv420p", "-c:a", "copy",
                        str(results_dir / out_name)
                    ]
                    fallback_cmd = [
                        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                        "-c:v", get_video_encoder(output_codec, prefer_gpu=False), "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "copy",
                        str(results_dir / out_name)
                    ]
                    if config.FFMPEG_USE_GPU:
                        run_ffmpeg(nvenc_cmd, fallback_args=fallback_cmd)
                    else:
                        run_ffmpeg(fallback_cmd)
                shutil.rmtree(segments_dir, ignore_errors=True)

        else:
            db.update_task_status(task_id, "PROCESSING", 50, "正在增强图片", stage="enhance")
            img = Image.open(input_path).convert("RGB")
            output, _ = upsampler.enhance(np.array(img)[:,:,::-1], outscale=params['upscale'])
            out_img = Image.fromarray(output[:,:,::-1])
            out_name = f"sr_{input_path.stem}.png"
            out_img.save(results_dir / out_name)
            img.save(run_dir / "preview_original.jpg")
            out_img.save(run_dir / "preview_upscaled.jpg")
            set_preview_from_path(task_id, "original", run_dir / "preview_original.jpg", 1)
            set_preview_from_path(task_id, "upscaled", run_dir / "preview_upscaled.jpg", 1)

        if not (results_dir / out_name).is_file() or not (results_dir / out_name).stat().st_size:
            raise RuntimeError(f"Output missing: {out_name}")
        units = {"unit_done": cumulative, "unit_total": cumulative, "unit_label": "帧"} if is_video else {}
        db.update_task_result(task_id, results_dir / out_name)
        db.update_task_status(task_id, "COMPLETED", 100, f"处理完成：{out_name}", stage="completed", **units)
        send_event(
            {
                "task_id": task_id,
                "task_category": "enhance",
                "status": "COMPLETED",
                "progress": 100,
                "message": "增强任务已完成",
                "stage": "completed",
                **units,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    except Exception as e:
        logger.error(f"Task failed: {e}", exc_info=True)
        db.update_task_status(task_id, "FAILED", message=str(e))
        send_event(
            {
                "task_id": task_id,
                "task_category": "enhance",
                "status": "FAILED",
                "message": str(e),
                "stage": "failed",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    finally:
        clear_preview_cache(task_id)
