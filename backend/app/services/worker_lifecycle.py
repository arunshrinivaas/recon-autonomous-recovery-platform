"""Single-owner background worker lifecycle & advisory process-lock coordination."""

import fcntl
import hashlib
import logging
import os
import tempfile
from typing import TextIO

from backend.app.agents.orchestrator import orchestrator
from backend.app.config import settings
from backend.app.services.kafka_consumer import kafka_consumer_manager
from backend.app.services.kafka_publisher import kafka_publisher
from backend.app.services.kafka_topics import ensure_recon_topics
from backend.app.services.monitoring_worker import monitor_worker

logger = logging.getLogger("recon.lifecycle")


class BackgroundWorkerLock:
    """Non-blocking OS-level advisory lock preventing duplicate background loops across processes."""

    def __init__(self, lock_key: str | None = None):
        digest = hashlib.sha256((lock_key or settings.database_url).encode("utf-8")).hexdigest()[:12]
        self.lock_path = os.path.join(tempfile.gettempdir(), f"recon_bg_worker_{digest}.lock")
        self._fh: TextIO | None = None

    @property
    def is_owner(self) -> bool:
        return self._fh is not None

    def try_acquire(self) -> bool:
        if self._fh is not None:
            return True
        fh = open(self.lock_path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n")
            fh.flush()
            self._fh = fh
            return True
        except OSError:
            fh.close()
            return False

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


class BackgroundServiceManager:
    """Coordinates safe startup, rollback-on-failure, and shutdown of RECON background loops."""

    def __init__(self):
        self._lock: BackgroundWorkerLock | None = None
        self.active_owner: bool = False

    async def start(self, *, role: str | None = None) -> bool:
        eff_role = (role or settings.runtime_role or "all").strip().lower()
        if eff_role == "api":
            logger.info("RECON_RUNTIME_ROLE=api; skipping background publisher/consumer/monitor startup.")
            self.active_owner = False
            return False

        lock = BackgroundWorkerLock(settings.database_url)
        if not lock.try_acquire():
            logger.warning(
                "Background worker lock already held by another process (%s); skipping duplicate background loops in pid=%d.",
                lock.lock_path,
                os.getpid(),
            )
            self.active_owner = False
            return False

        self._lock = lock
        try:
            if settings.event_bus_mode == "kafka":
                await ensure_recon_topics(
                    bootstrap_servers=settings.kafka_bootstrap_servers,
                    partitions=settings.kafka_topic_partitions,
                    replication_factor=settings.kafka_replication_factor,
                )
                await kafka_publisher.start()
                try:
                    await kafka_consumer_manager.start_all()
                except Exception:
                    await kafka_publisher.stop()
                    raise
                monitor_worker.start(orchestrator=orchestrator)
            else:
                monitor_worker.start(orchestrator=orchestrator)
            self.active_owner = True
            return True
        except Exception:
            self.active_owner = False
            if self._lock is not None:
                self._lock.release()
                self._lock = None
            raise

    async def stop(self) -> None:
        try:
            if self.active_owner:
                if settings.event_bus_mode == "kafka":
                    await monitor_worker.stop()
                    try:
                        await kafka_consumer_manager.stop_all()
                    finally:
                        await kafka_publisher.stop()
                else:
                    await monitor_worker.stop()
        finally:
            self.active_owner = False
            if self._lock is not None:
                self._lock.release()
                self._lock = None


background_manager = BackgroundServiceManager()
