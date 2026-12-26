"""Standalone worker entrypoint (`python -m api.worker`) for split API/worker deployments."""

from __future__ import annotations

import signal
import threading

from dotenv import load_dotenv

from api.config import APISettings
from api.persistence.store import APIStore
from api.services.execution_service import ExecutionService
from api.services.registry import ServiceRegistry
from api.worker.runner import ExecutionWorker
from shared.db import JobStorage
from shared.logging import configure_logging, get_logger
from shared.models import load_config

logger = get_logger("api.worker")


def main() -> int:
    load_dotenv()
    settings = APISettings()
    configure_logging(log_file=settings.log_file if settings.log_file is not None else "__DEFAULT__")

    app_config = load_config(settings.app_config_path)
    if settings.db_path:
        app_config.storage.db_path = settings.db_path

    storage = JobStorage(app_config.storage.db_path)
    store = APIStore(app_config.storage.db_path)
    registry = ServiceRegistry()
    exec_service = ExecutionService(
        config=app_config,
        store=store,
        registry=registry,
        max_retries=settings.max_execution_retries,
    )
    worker = ExecutionWorker(
        store=store,
        storage=storage,
        execution_service=exec_service,
        registry=registry,
        poll_interval_sec=settings.worker_poll_interval_sec,
        scheduler_enabled=settings.scheduler_enabled,
        scheduler_poll_interval_sec=settings.scheduler_poll_interval_sec,
    )
    exec_service.attach_worker(worker)

    stop_event = threading.Event()

    def _handle_sig(signum: int, frame: object) -> None:
        logger.info("Received signal %s — shutting down worker gracefully.", signum)
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_sig)
            except (ValueError, OSError):
                pass

    worker.start(recover_stale=True)
    try:
        while not stop_event.wait(0.5):
            pass
    finally:
        worker.stop(timeout_sec=settings.shutdown_timeout_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
