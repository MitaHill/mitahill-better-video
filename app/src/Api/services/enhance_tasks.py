import json
from pathlib import Path

from app.src.Database import core as db
from app.src.Utils.http import ffprobe_info, is_filename_safe, secure_filename

from .uploads import new_task_dirs, save_upload_to_disk


def create_enhance_task(
    upload,
    params,
    client_ip,
    output_root,
    upload_root,
    logger,
    reserved_task_id=None,
):
    if not upload.filename or not is_filename_safe(upload.filename):
        return None, "invalid filename"

    task_id, run_dir, upload_dir = new_task_dirs(output_root, upload_root, reserved_task_id=reserved_task_id)

    filename = secure_filename(upload.filename)
    input_path = upload_dir / filename
    save_upload_to_disk(upload, input_path)

    size_mb = input_path.stat().st_size / (1024 * 1024)
    input_type = params["input_type"]

    image_error = None
    if input_type == "Video":
        info = ffprobe_info(input_path)
    else:
        info = {"width": 0, "height": 0, "fps": 0, "duration": 0, "video_codec": None, "audio_codec": None}
        try:
            from PIL import Image

            with Image.open(input_path) as img:
                img.verify()
            with Image.open(input_path) as img:
                info["width"], info["height"] = img.size
        except Exception:
            image_error = "当前输入类型为「图片」，但上传的文件不是有效图片；若为视频请切换输入类型为「视频」。"

    video_info = {
        "size_mb": round(size_mb, 2),
        "filename": filename,
        "upload_path": str(input_path),
        **info,
    }

    if input_type == "Video":
        video_codec = (video_info.get("video_codec") or "").lower()
        audio_codec = (video_info.get("audio_codec") or "").lower()
        if video_codec == "mpeg2video" and audio_codec == "mp2":
            logger.info("MPEG2 + MP2 detected for task %s; allowing non-AAC audio.", task_id)

    task_params = {
        **params,
        "filename": filename,
        "upload_path": str(input_path),
        "source_video_codec": video_info.get("video_codec"),
    }

    reject_reason = None
    if input_type == "Image" and image_error:
        reject_reason = image_error
    elif input_type == "Video":
        video_codec = (video_info.get("video_codec") or "").lower()
        allowed_video = {"h264", "hevc", "h265", "mpeg2video"}
        if not video_codec or video_codec not in allowed_video:
            reject_reason = "仅支持 H.264/H.265/MPEG2 视频编码。"

    if reject_reason:
        db.create_task(task_id, client_ip, task_params, video_info, task_category="enhance", status="FAILED")
        db.update_task_status(task_id, "FAILED", progress=0, message=reject_reason)
        return task_id, reject_reason

    db.create_task(task_id, client_ip, task_params, video_info, task_category="enhance")
    return task_id, None


def find_result_file(task, output_root):
    result_path = task.get("result_path")
    if result_path:
        path = Path(result_path)
        if path.is_file():
            return path

    params = json.loads(task.get("task_params") or "{}")
    if params.get("_workflow_attempt"):
        # 重试生成的产物以已提交路径为准，避免回退到上一次执行的文件。
        return None
    run_results = output_root / f"run_{task['task_id']}" / "results"
    if run_results.is_dir():
        zipped = sorted(path for path in run_results.glob("*.zip") if path.is_file())
        if zipped:
            return zipped[0]
        files = sorted(path for path in run_results.iterdir() if path.is_file())
        if files:
            return files[0]

    filename = params.get("filename")
    if not filename:
        return None
    # 兼容历史版本直接落在 output_root 的单文件结果，避免使用通配符跨任务误匹配。
    stem = Path(filename).stem
    for ext in (".mp4", ".png"):
        candidate = output_root / f"sr_{stem}{ext}"
        if candidate.is_file():
            return candidate
    return None
