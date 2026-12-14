import fcntl
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

logger = logging.getLogger("RKNN_LOCK")

DEFAULT_RKNN_LOCK_PATH = "/workspace/storage/.rknn_npu.lock"
_THREAD_LOCK = threading.RLock()


def resolve_rknn_lock_path(explicit_path: Optional[str] = None) -> Path:
    raw = str(explicit_path or os.getenv("RKNN_NPU_LOCK_PATH") or DEFAULT_RKNN_LOCK_PATH).strip()
    path = Path(raw)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        fallback = Path("/tmp/bettervideo_rknn_npu.lock")
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


@contextmanager
def rknn_npu_lock(owner: str = "rknn", *, lock_path: Optional[str] = None) -> Iterator[Path]:
    """Cross-process exclusive mutex for RK3588 NPU tasks (Whisper, Super-Resolution, warmup)."""
    path = resolve_rknn_lock_path(lock_path)
    started = time.monotonic()
    with _THREAD_LOCK:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o666)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logger.info("RKNN NPU lock busy; [%s] waiting on %s ...", owner, path)
                fcntl.flock(fd, fcntl.LOCK_EX)
                waited = time.monotonic() - started
                logger.info("RKNN NPU lock acquired by [%s] after %.2fs", owner, waited)

            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid()}:{owner}\n".encode("utf-8", errors="ignore"))
            except OSError:
                pass

            yield path
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
