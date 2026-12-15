import shutil
from pathlib import Path

from app.src.Database import core as db
from app.src.Utils.http import ffprobe_info, is_filename_safe, secure_filename


def _task_id_available(task_id, output_base=None, upload_base=None):
    if db.get_task(task_id):
        return False
    if output_base and (output_base / f"run_{task_id}").exists():
        return False
    if upload_base and (upload_base / f"run_{task_id}").exists():
        return False
    return True


def new_task_id(output_root=None, upload_root=None, reserved_task_id=None):
    output_base = Path(output_root) if output_root else None
    upload_base = Path(upload_root) if upload_root else None

    if reserved_task_id:
        task_id = str(reserved_task_id).strip()
        if not task_id.isdigit() or len(task_id) != 4:
            raise ValueError("reserved task id must be a 4-digit number")
        if _task_id_available(task_id, output_base, upload_base):
            return task_id
        raise RuntimeError(f"task id {task_id} is already in use")

    # 0000 留给启动自检。9500-9999 留给批次总任务。
    # 这里同时避开遗留 run 目录，防止撞到半清理状态的旧任务。
    for index in range(1, 9_500):
        task_id = f"{index:04d}"
        if _task_id_available(task_id, output_base, upload_base):
            return task_id
    raise RuntimeError("failed to allocate a unique 4-digit task id")


def new_task_dirs(output_root, upload_root, reserved_task_id=None):
    while True:
        task_id = new_task_id(output_root=output_root, upload_root=upload_root, reserved_task_id=reserved_task_id)
        run_dir = output_root / f"run_{task_id}"
        try:
            run_dir.mkdir(parents=True)
        except FileExistsError:
            if reserved_task_id:
                raise RuntimeError(f"task id {task_id} is already in use") from None
            continue
        upload_dir = upload_root / f"run_{task_id}"
        try:
            upload_dir.mkdir(parents=True)
        except Exception:
            cleanup_task_dirs(run_dir)
            raise
        return task_id, run_dir, upload_dir


def cleanup_task_dirs(*dirs):
    """回滚尚未入库的临时任务目录，避免失败上传泄漏磁盘和任务号。"""
    for directory in dirs:
        if directory is None:
            continue
        path = Path(directory)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)


def save_upload_to_disk(upload, path):
    """把上传内容写盘。

    文件 I/O 不会让出 eventlet，而主进程的 Web 服务和 GPU 采样跑在同一个事件循环
    里，直接 save 一个大视频会让整站在拷贝期间没有响应，所以丢进原生线程池做。
    启动自检是没打 monkey patch 的独立子进程，那里保持原来的直接写。
    """
    from eventlet import patcher, tpool

    if patcher.is_monkey_patched("thread"):
        tpool.execute(upload.save, str(path))
    else:
        upload.save(path)


def save_uploaded_files(files, root_dir):
    saved = []
    for upload in files:
        if not upload or not upload.filename:
            continue
        if not is_filename_safe(upload.filename):
            return None, f"invalid filename: {upload.filename}"
        filename = secure_filename(upload.filename)
        path = root_dir / filename
        save_upload_to_disk(upload, path)
        size_mb = path.stat().st_size / (1024 * 1024)
        info = ffprobe_info(path)
        saved.append(
            {
                "filename": filename,
                "upload_path": str(path),
                "size_mb": round(size_mb, 2),
                **info,
            }
        )
    return saved, None


def classify_media(saved_files):
    videos = []
    audios = []
    unknown = []
    for item in saved_files:
        if item.get("has_video"):
            videos.append(item)
        elif item.get("has_audio"):
            audios.append(item)
        else:
            unknown.append(item)
    return videos, audios, unknown
