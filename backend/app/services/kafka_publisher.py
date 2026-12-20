import asyncio
import json
import logging
import os
import random
from sqlalchemy import update
from sqlalchemy.orm import Session

from aiokafka import AIOKafkaProducer

from backend.app import database
from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.outbox import OutboxEvent
from backend.app.services.kafka_topics import route_topic, select_event_key
from backend.app.services.observability import log_operational_event, metrics
from backend.app.services.outbox_service import OutboxService

logger = logging.getLogger("recon.kafka.publisher")


def build_event_envelope(event: OutboxEvent) -> dict:
    payload = json.loads(event.payload_json) if event.payload_json else {}
    return {
        "event_id": event.id,
        "event_type": event.event_type,
        "schema_version": "1.0",
        "event_version": "1.0",
        "aggregate_id": event.aggregate_id,
        "transaction_id": payload.get("transaction_id"),
        "correlation_id": payload.get("correlation_id") or event.aggregate_id,
        "occurred_at": event.created_at.isoformat(),
        "producer": "recon-outbox-publisher",
        "payload": payload,
    }


class KafkaOutboxPublisher:
    """Publishes committed outbox events to Apache Kafka with bounded retries & ack gating."""

    def __init__(
        self,
        bootstrap_servers: str | None = None,
        client_id: str | None = None,
        publish_timeout: float | None = None,
        retry_limit: int | None = None,
        poll_interval_seconds: float = 1.0,
        worker_id: str = "kafka-outbox-publisher-1",
    ):
        self.bootstrap_servers = bootstrap_servers or settings.kafka_bootstrap_servers
        self.client_id = client_id or settings.kafka_client_id
        self.publish_timeout = publish_timeout or settings.kafka_publish_timeout
        self.retry_limit = retry_limit or settings.kafka_retry_limit
        self.poll_interval = poll_interval_seconds
        self.worker_id = worker_id if worker_id != "kafka-outbox-publisher-1" else f"kafka-outbox-publisher-{os.getpid()}"

        self._producer: AIOKafkaProducer | None = None
        self._running = False
        self._task: asyncio.Task | None = None

        self.kafka_connected: bool = False
        self.last_successful_publish_at: str | None = None
        self.failed_publish_count: int = 0

    @property
    def status(self) -> str:
        if self._running and self._task and not self._task.done():
            return "RUNNING"
        return "STOPPED"

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._producer = AIOKafkaProducer(
            bootstrap_servers=self.bootstrap_servers,
            client_id=self.client_id,
            acks="all",
            enable_idempotence=True,
        )
        try:
            await asyncio.wait_for(self._producer.start(), timeout=self.publish_timeout)
        except Exception:
            try:
                await self._producer.stop()
            except Exception:
                pass
            self._producer = None
            self.kafka_connected = False
            raise
        self.kafka_connected = True
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("KafkaOutboxPublisher started (client_id=%s).", self.client_id)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        # Release any still-CLAIMED events owned by this publisher so shutdown never leaves locks
        try:
            with database.SessionLocal() as db:
                db.execute(
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.status == "CLAIMED",
                        OutboxEvent.claimed_by == self.worker_id,
                    )
                    .values(status="PENDING", claimed_by=None, claimed_at=None)
                )
                db.commit()
        except Exception:
            logger.exception("Failed releasing claimed outbox rows on shutdown")

        if self._producer:
            try:
                await self._producer.stop()
            finally:
                self._producer = None
                self.kafka_connected = False
        logger.info("KafkaOutboxPublisher stopped.")

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.publish_pending_batch()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Error in KafkaOutboxPublisher loop")

            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                break

    async def publish_pending_batch(self, limit: int = 50) -> int:
        """Claim pending outbox rows, release DB lock, publish to Kafka, then mark PUBLISHED."""
        with database.SessionLocal() as db:
            claimed = OutboxService(db).claim_pending_events(
                worker_id=self.worker_id, limit=limit
            )
            # Detach/snapshot values before closing DB session & releasing any row locks
            batch = [
                (
                    evt.id,
                    evt.event_type,
                    evt.retry_count,
                    route_topic(evt.event_type),
                    select_event_key(evt, json.loads(evt.payload_json or "{}")),
                    build_event_envelope(evt),
                )
                for evt in claimed
            ]

        if not batch:
            return 0

        published_count = 0
        for evt_id, _etype, current_retries, topic, key, envelope in batch:
            success, err_msg = await self._publish_with_retries(topic, key, envelope)
            with database.SessionLocal() as db:
                row = db.get(OutboxEvent, evt_id)
                if not row:
                    continue
                if success:
                    row.status = "PUBLISHED"
                    row.processed_at = utc_now()
                    row.last_error = None
                    self.last_successful_publish_at = row.processed_at.isoformat()
                    published_count += 1
                    metrics.inc("recon_events_published_total", labels={"topic": topic, "outcome": "ok"})
                    log_operational_event(
                        service="recon.kafka.publisher",
                        event="outbox_event_published",
                        correlation_id=envelope.get("correlation_id"),
                        worker_id=self.worker_id,
                        outcome="published",
                        details={"topic": topic},
                    )
                else:
                    row.retry_count = current_retries + 1
                    row.last_error = err_msg
                    metrics.inc("recon_events_published_total", labels={"topic": topic, "outcome": "retry_or_fail"})
                    if row.retry_count >= self.retry_limit:
                        row.status = "FAILED"
                        self.failed_publish_count += 1
                        log_operational_event(
                            service="recon.kafka.publisher",
                            event="outbox_event_failed",
                            severity="ERROR",
                            correlation_id=envelope.get("correlation_id"),
                            worker_id=self.worker_id,
                            outcome="failed",
                            details={"topic": topic},
                        )
                    else:
                        row.status = "PENDING"
                        row.claimed_by = None
                        row.claimed_at = None
                db.commit()

        return published_count

    async def _publish_with_retries(
        self, topic: str, key: str, envelope: dict
    ) -> tuple[bool, str | None]:
        if not self._producer:
            self.kafka_connected = False
            return False, "Kafka producer is not started."

        value_bytes = json.dumps(envelope).encode("utf-8")
        key_bytes = key.encode("utf-8")
        last_err = "Unknown Kafka publish error"

        for attempt in range(self.retry_limit):
            try:
                await asyncio.wait_for(
                    self._producer.send_and_wait(
                        topic, value=value_bytes, key=key_bytes
                    ),
                    timeout=self.publish_timeout,
                )
                self.kafka_connected = True
                return True, None
            except Exception as exc:
                last_err = str(exc) or exc.__class__.__name__
                self.kafka_connected = False
                if attempt + 1 < self.retry_limit:
                    backoff = (0.4 * (2**attempt)) + random.uniform(0.0, 0.05)
                    await asyncio.sleep(backoff)

        return False, last_err


kafka_publisher = KafkaOutboxPublisher()
