from pathlib import Path
import json
import math

from app.src.Database import core as db
from app.src.Utils.http import ffprobe_info, is_filename_safe, secure_filename

from .uploads import classify_media, cleanup_task_dirs, new_task_dirs, save_upload_to_disk, save_uploaded_files


def _collect_conversion_uploads(req):
    files = req.files.getlist("media_files")
    if files:
        return files
    files = req.files.getlist("files")
    if files:
        return files
    videos = req.files.getlist("videos") or req.files.getlist("video")
    audios = req.files.getlist("audios") or req.files.getlist("audio")
    return [*videos, *audios]


def _save_watermark_images(req, upload_dir):
    images = req.files.getlist("watermark_images")
    if not images:
        one = req.files.get("watermark_image")
        if one:
            images = [one]
    out = []
    for image in images:
        if not image or not image.filename:
            continue
        if not is_filename_safe(image.filename):
            return None, "invalid watermark image filename"
        wm_name = secure_filename(image.filename)
        wm_path = upload_dir / wm_name
        save_upload_to_disk(image, wm_path)
        out.append(str(wm_path))
    return out, None


def create_conversion_task(
    req,
    client_ip,
    params,
    output_root,
    upload_root,
):
    media_files = _collect_conversion_uploads(req)
    if not media_files:
        return None, "at least one audio/video media file is required"
    filenames = [secure_filename(f.filename) for f in media_files if f and f.filename]
    if len(filenames) != len(set(filenames)):
        return None, "同一批转换不能包含重名文件，请重命名后上传"
    if len({Path(name).stem for name in filenames}) != len(filenames):
        return None, "同一批转换不能包含同名但不同扩展名的文件，避免输出互相覆盖"
    try:
        dates = json.loads(req.form.get("source_file_times") or "[]")
        if not isinstance(dates, list):
            raise ValueError("source_file_times must be a list")
        source_times = {}
        for item in dates:
            name = item["filename"]
            value = float(item["last_modified_ms"])
            if name not in filenames or not math.isfinite(value) or not 0 <= value <= 4102444800000:
                raise ValueError("invalid source file date")
            source_times[name] = value
        params["source_file_times"] = source_times
    except (ValueError, TypeError, KeyError):
        return None, "原文件修改日期无效"

    task_id, run_dir, upload_dir = new_task_dirs(output_root, upload_root)
    committed = False
    try:
        media_dir = upload_dir / "media"
        media_dir.mkdir(parents=True, exist_ok=True)

        saved, err = save_uploaded_files(media_files, media_dir)
        if err:
            return None, err
        if not saved:
            return None, "no valid media files"
        videos, audios, unknown = classify_media(saved)
        if unknown:
            return None, f"unsupported media files: {', '.join(item['filename'] for item in unknown)}"
        if audios:
            return None, "audio-only files are not supported for conversion"
        if not videos:
            return None, "at least one valid video file is required"

        watermark_images, err = _save_watermark_images(req, upload_dir)
        if err:
            return None, err

        params["video_files"] = videos
        params["watermark_images"] = watermark_images

        first_video = Path(videos[0]["upload_path"])
        first_info = ffprobe_info(first_video)
        video_info = {
            "filename": videos[0]["filename"],
            "upload_path": videos[0]["upload_path"],
            "size_mb": videos[0]["size_mb"],
            "video_count": len(videos),
            **first_info,
        }
        db.create_task(task_id, client_ip, params, video_info, task_category="convert")
        committed = True
        return task_id, None
    finally:
        if not committed:
            cleanup_task_dirs(run_dir, upload_dir)
