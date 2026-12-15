import eventlet
eventlet.monkey_patch()

import logging
import os
import signal
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.src.Config.logging_setup import configure_logging
from app.src.Utils.banner import print_banner
from app.src.Services.gpu_sampler_service import GpuSamplerService
from app.src.Services.worker_service import WorkerService
from flask_socketio import SocketIO, join_room, leave_room
from app.src.Api.services.admin import get_transcription_config
from app.src.Api.services.batch_tasks import get_batch_status

logger = logging.getLogger("MAIN")


def _build_worker_service():
    return WorkerService()


def _build_gpu_sampler_service():
    return GpuSamplerService(interval_sec=1.0, retention_hours=24)


def main():
    print_banner()
    configure_logging(component="server")
    from app.src.Config import settings as config
    from app.src.Database import core as db
    from app.src.Database import admin as db_admin
    from app.src.Api.http import create_app
    init_info = config.initialize_context()
    db.init_db()
    db_admin.ensure_admin_password(config.ADMIN_INITIAL_PASSWORD)
    db_admin.ensure_real_ip_trusted_proxies(config.REAL_IP_TRUSTED_PROXIES_RAW)
    if not config.TRANSCRIPTION_LITE:
        from app.src.Services.startup_self_check_service import run_startup_self_check_subprocess

        transcription_config = get_transcription_config()
        run_startup_self_check_subprocess(config_payload=transcription_config)
    logger.info("Init recommendations: %s", init_info)

    worker_service = _build_worker_service()
    worker_service.start()
    logger.info("Worker status: %s", worker_service.status())
    gpu_sampler_service = _build_gpu_sampler_service()

    def shutdown_handler(*_args):
        logger.info("Shutting down services...")
        if gpu_sampler_service is not None:
            gpu_sampler_service.stop()
        worker_service.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    app = create_app(worker_service)
    socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")
    app.extensions["socketio"] = socketio

    def _emit_accelerator_sample(rows, collected_at):
        socketio.emit(
            "accelerator_sample",
            {
                "ts": collected_at,
                "rows": rows,
            },
            to="admin_metrics",
        )

    gpu_sampler_service.set_on_sample(_emit_accelerator_sample)
    gpu_sampler_service.start()
    logger.info("Accelerator sampler status: %s", gpu_sampler_service.status())

    @socketio.on("join_admin_metrics")
    def on_join_admin_metrics():
        join_room("admin_metrics")

    @socketio.on("leave_admin_metrics")
    def on_leave_admin_metrics():
        leave_room("admin_metrics")

    @socketio.on("leave")
    def on_leave(data):
        task_id = (data or {}).get("task_id")
        if task_id:
            leave_room(task_id)

    @socketio.on("join")
    def on_join(data):
        task_id = (data or {}).get("task_id")
        if task_id:
            join_room(task_id)
            task = db.get_task(task_id)
            if task:
                socketio.emit(
                    "frame",
                    {
                        "task_id": task_id,
                        "task_category": task.get("task_category"),
                        "status": task.get("status"),
                        "progress": task.get("progress"),
                        "message": task.get("message"),
                        "stage": str(task.get("status") or "").lower(),
                        "updated_at": task.get("updated_at"),
                    },
                    room=task_id,
                )
            else:
                batch = get_batch_status(task_id)
                if batch:
                    socketio.emit("frame", batch, room=task_id)

    host = os.getenv("BETTERVIDEO_HOST", "0.0.0.0") if config.TRANSCRIPTION_LITE else "0.0.0.0"
    socketio.run(app, host=host, port=config.SERVER_PORT)


if __name__ == "__main__":
    main()
