import asyncio
import json
import logging
import os
import socket
import uuid

from sqlalchemy import inspect, select

from backend.app import database
from backend.app.database import utc_now
from backend.app.models.worker_heartbeat import WorkerHeartbeat
from backend.app.services.auren_projector import evaluate_expired_auren_correlations
from backend.app.services.outbox_service import OutboxService

logger = logging.getLogger("recon.worker")


class ContinuousMonitorWorker:
    """Asyncio background worker for outbox claiming & scheduled reconciliation."""

    def __init__(self, poll_interval_seconds: float = 2.0):
        self.poll_interval = poll_interval_seconds
        self._running = False
        self._task: asyncio.Task | None = None
        self.last_cycle_at: str | None = None
        self.cycles_completed: int = 0

    @property
    def status(self) -> str:
        return "RUNNING" if (self._running and self._task and not self._task.done()) else "STOPPED"

    def start(self, orchestrator=None) -> None:
        if self._task is not None and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop(orchestrator))
        logger.info("Continuous transaction monitoring worker started.")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self.cycles_completed > 0:
            try:
                with database.SessionLocal() as db:
                    self._write_heartbeat(db, status="STOPPED", consumers=[])
            except Exception:
                pass
        logger.info("Continuous transaction monitoring worker stopped.")

    def _write_heartbeat(
        self,
        db,
        *,
        status: str,
        kafka_connected: bool = False,
        consumers: list[dict] | None = None,
    ) -> None:
        from backend.app.config import settings

        if db.bind is None or not inspect(db.bind).has_table("worker_heartbeats"):
            return
        if settings.database_url and str(db.bind.url) != settings.database_url and "sqlite" in settings.database_url:
            return
        worker_id = f"{socket.gethostname()}-pid-{os.getpid()}"
        now = utc_now()
        row = db.scalar(select(WorkerHeartbeat).where(WorkerHeartbeat.worker_id == worker_id))
        healthy_cnt = sum(1 for c in (consumers or []) if c.get("healthy"))
        total_cnt = len(consumers or [])
        if not row:
            row = WorkerHeartbeat(
                id=f"whb_{uuid.uuid4().hex[:12]}",
                worker_id=worker_id,
                role=os.getenv("RECON_RUNTIME_ROLE", "worker"),
                status=status,
                kafka_connected=kafka_connected,
                kafka_groups_healthy=healthy_cnt,
                kafka_groups_total=total_cnt,
                consumers_json=json.dumps(consumers or []),
                last_cycle_at=now,
                last_heartbeat_at=now,
                updated_at=now,
            )
            db.add(row)
        else:
            row.status = status
            row.kafka_connected = kafka_connected
            row.kafka_groups_healthy = healthy_cnt
            row.kafka_groups_total = total_cnt
            row.consumers_json = json.dumps(consumers or [])
            row.last_cycle_at = now
            row.last_heartbeat_at = now
            row.updated_at = now
        db.commit()

    async def _run_loop(self, orchestrator) -> None:
        tick = 0
        while self._running:
            try:
                from backend.app.config import settings

                consumers_health: list[dict] = []
                kafka_ok = False
                if settings.event_bus_mode == "kafka":
                    from backend.app.services.kafka_consumer import kafka_consumer_manager
                    from backend.app.services.kafka_publisher import kafka_publisher

                    consumers_health = await kafka_consumer_manager.get_health_async()
                    kafka_ok = bool(kafka_publisher.kafka_connected)

                with database.SessionLocal() as db:
                    inc_lag = next(
                        (
                            c.get("lag")
                            for c in consumers_health
                            if c.get("consumer_group") == "recon-incident-investigation"
                        ),
                        None,
                    )
                    evaluate_expired_auren_correlations(
                        db, orchestrator_inst=orchestrator, consumer_lag=inc_lag
                    )

                    if settings.event_bus_mode != "kafka":
                        outbox = OutboxService(db)
                        if tick % 15 == 0:
                            outbox.recover_missed_transactions()
                        outbox.process_pending_batch(
                            worker_id=f"async-monitor-{os.getpid()}",
                            limit=50,
                            orchestrator=orchestrator,
                        )
                    self.last_cycle_at = utc_now().isoformat()
                    self.cycles_completed += 1

                    hb_status = (
                        "HEALTHY"
                        if (settings.event_bus_mode != "kafka" or (kafka_ok and len(consumers_health) > 0 and all(c.get("healthy") for c in consumers_health)))
                        else ("STARTING" if tick < 3 else "DEGRADED")
                    )
                    self._write_heartbeat(
                        db,
                        status=hb_status,
                        kafka_connected=kafka_ok,
                        consumers=consumers_health,
                    )
            except Exception:
                logger.exception("Error in continuous monitoring loop")

            tick += 1
            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                break


monitor_worker = ContinuousMonitorWorker()
