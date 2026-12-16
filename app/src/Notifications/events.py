import atexit
from collections import deque
from threading import Condition, Thread

import requests

from app.src.Config import settings as config


def _event_priority(payload):
    if payload.get("status") in {"COMPLETED", "FAILED", "CANCELLED", "PAUSED", "SKIPPED"}:
        return 2
    # 编码与合并事件也携带帧数，不能被当作积压的逐帧进度清理。
    if payload.get("task_category") == "enhance" and payload.get("stage") in {"encode", "merge"}:
        return 1
    if payload.get("status") == "PROCESSING" and "unit_done" in payload and not payload.get("preview_reset"):
        return 0
    return 1


class _EventSender:
    def __init__(self, max_pending=32):
        self._max_pending = max_pending
        self._pending = deque()
        self._ready = Condition()
        self._thread = None
        self._closing = False

    def enqueue(self, endpoint, headers, payload):
        priority = _event_priority(payload)
        with self._ready:
            if self._closing:
                return
            if priority == 2:
                # 任务结束后，积压的逐帧进度无需继续占用发送队列。
                task_id = payload.get("task_id")
                self._pending = deque(
                    event for event in self._pending
                    if event[0] != 0 or event[3].get("task_id") != task_id
                )
            if len(self._pending) >= self._max_pending:
                oldest = min(range(len(self._pending)), key=lambda i: self._pending[i][0])
                if self._pending[oldest][0] > priority:
                    return
                del self._pending[oldest]
            self._pending.append((priority, endpoint, headers, payload))
            if self._thread is None:
                self._thread = Thread(target=self._send, name="event-sender", daemon=True)
                self._thread.start()
            self._ready.notify()

    def _send(self):
        with requests.Session() as session:
            while True:
                with self._ready:
                    self._ready.wait_for(lambda: self._pending or self._closing)
                    if not self._pending:
                        return
                    _, endpoint, headers, payload = self._pending.popleft()
                try:
                    session.post(endpoint, json=payload, timeout=0.5, headers=headers)
                except Exception:
                    pass

    def close(self):
        with self._ready:
            self._closing = True
            self._ready.notify()
        if self._thread is not None:
            # 短生命周期的任务进程退出前，给状态事件留出发送时间。
            self._thread.join(timeout=1.5)


_sender = _EventSender()
atexit.register(_sender.close)


def send_event(payload):
    endpoint = config.EVENTS_ENDPOINT
    if not endpoint:
        return
    headers = {}
    if config.EVENTS_SHARED_TOKEN:
        headers["X-Event-Token"] = config.EVENTS_SHARED_TOKEN
    _sender.enqueue(endpoint, headers, dict(payload))
