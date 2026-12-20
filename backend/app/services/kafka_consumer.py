import asyncio
import json
import logging
import random
import time
import uuid
from datetime import timedelta
from typing import Callable

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, ConsumerRebalanceListener, TopicPartition
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import database
from backend.app.agents.orchestrator import orchestrator
from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.consumer_idempotency import (
    ConsumerProcessedEvent,
    KafkaDlqEvent,
    NotificationRecord,
    OperationalAnalytic,
)
from backend.app.models.transaction import Transaction
from backend.app.services.auren_projector import is_auren_envelope, project_auren_event
from backend.app.services.incident_service import IncidentService
from backend.app.services.observability import log_operational_event, metrics
from backend.app.services.reconciliation_engine import ReconciliationEngine

logger = logging.getLogger("recon.kafka.consumer")

SUPPORTED_SCHEMA_VERSION = "1.0"


class EnvelopeValidationError(Exception):
    pass


def validate_event_envelope(raw_value: bytes | None) -> dict:
    if not raw_value:
        raise EnvelopeValidationError("Empty Kafka message payload.")
    try:
        data = json.loads(raw_value.decode("utf-8"))
    except Exception as exc:
        raise EnvelopeValidationError(f"Invalid JSON payload: {exc}") from exc

    if not isinstance(data, dict):
        raise EnvelopeValidationError("Event envelope must be a JSON object.")
    for field in ("event_id", "event_type", "aggregate_id"):
        if not data.get(field):
            raise EnvelopeValidationError(f"Missing required envelope field '{field}'.")
    ver = data.get("schema_version") or data.get("event_version")
    if not ver:
        raise EnvelopeValidationError("Missing required envelope field 'schema_version'.")
    if str(ver) != SUPPORTED_SCHEMA_VERSION:
        raise EnvelopeValidationError(
            f"Unsupported schema_version '{ver}'."
        )
    return data


def _handle_incident_investigation(db: Session, envelope: dict) -> None:
    if is_auren_envelope(envelope):
        project_auren_event(db, envelope)
        return

    payload = envelope.get("payload") or {}
    txn_id = envelope.get("transaction_id") or payload.get("transaction_id") or envelope.get("aggregate_id")
    txn = db.get(Transaction, txn_id)
    if not txn:
        return

    outcome = ReconciliationEngine(db).reconcile_transaction(txn)
    if outcome.anomalies:
        inc_svc = IncidentService(db)
        for anomaly in outcome.anomalies:
            inc, is_new = inc_svc.create_or_get_unresolved(
                transaction_id=txn.id,
                anomaly=anomaly,
                evidence=outcome.evidence,
            )
            if is_new or not inc.rca_json:
                # Dynamic specialist selection; never executes financial recovery automatically
                orchestrator.investigate(db, inc)


def _handle_analytics(db: Session, envelope: dict) -> None:
    etype = str(envelope.get("event_type", "")).upper()
    keys = ["events_processed_total"]
    if etype.startswith("TRANSACTION") or etype.startswith("PAYMENT"):
        keys.append("transactions_events_total")
    elif etype.startswith("ORDER"):
        keys.append("orders_events_total")
    elif etype.startswith("RECOVERY"):
        keys.append("recoveries_events_total")
        if etype == "RECOVERY_APPROVED":
            keys.append("recoveries_approved_total")
        elif etype == "RECOVERY_REJECTED":
            keys.append("recoveries_rejected_total")
        elif etype == "RECOVERY_VERIFIED":
            keys.append("recoveries_verified_total")
    elif etype.startswith("INCIDENT"):
        keys.append("incidents_investigated_total")

    for k in keys:
        row = db.scalar(select(OperationalAnalytic).where(OperationalAnalytic.metric_key == k))
        if not row:
            row = OperationalAnalytic(
                id=f"ana_{uuid.uuid4().hex[:10]}",
                metric_key=k,
                metric_value=1,
                updated_at=utc_now(),
            )
            db.add(row)
        else:
            row.metric_value += 1
            row.updated_at = utc_now()


def _handle_notifications(db: Session, envelope: dict) -> None:
    event_id = str(envelope["event_id"])
    etype = str(envelope.get("event_type", "EVENT"))
    agg_id = str(envelope.get("aggregate_id", "unknown"))
    notif_type = f"EVENT_{etype}"
    existing = db.scalar(
        select(NotificationRecord).where(
            NotificationRecord.event_id == event_id,
            NotificationRecord.notification_type == notif_type,
        )
    )
    if existing:
        return
    db.add(
        NotificationRecord(
            id=f"ntf_{uuid.uuid4().hex[:10]}",
            event_id=event_id,
            notification_type=notif_type,
            target_entity_id=agg_id,
            message=f"Recorded {etype} for {agg_id}",
            status="RECORDED",
            created_at=utc_now(),
        )
    )


class _RebalanceTracker(ConsumerRebalanceListener):
    def __init__(self, owner: "ReconKafkaConsumer"):
        self.owner = owner

    async def on_partitions_revoked(self, revoked):
        self.owner._rebalance_active = True
        self.owner.rebalance_count += 1
        revoked_set = set(revoked or [])
        if revoked_set:
            self.owner.owned_partitions -= revoked_set
        else:
            self.owner.owned_partitions.clear()
        self.owner.assigned_partitions = sorted(
            f"{tp.topic}:{tp.partition}" for tp in self.owner.owned_partitions
        )
        # Wait briefly for any in-flight tasks on revoked partitions to settle before rebalance completes
        await self.owner.wait_for_in_flight(timeout=2.0)

    async def on_partitions_assigned(self, assigned):
        self.owner._rebalance_active = True
        self.owner.owned_partitions = set(assigned or [])
        self.owner.assigned_partitions = sorted(
            f"{tp.topic}:{tp.partition}" for tp in self.owner.owned_partitions
        )


class ReconKafkaConsumer:
    """Hardened idempotent Kafka consumer with manual offset commit, bounded concurrency, and DLQ routing."""

    def __init__(
        self,
        *,
        consumer_group: str,
        topics: list[str],
        handler: Callable[[Session, dict], None],
        bootstrap_servers: str | None = None,
        retry_limit: int = 3,
        max_concurrency: int = 4,
        stale_processing_seconds: int = 300,
    ):
        self.consumer_group = consumer_group
        self.topics = topics
        self.handler = handler
        self.bootstrap_servers = bootstrap_servers or settings.kafka_bootstrap_servers
        self.retry_limit = max(1, retry_limit)
        self.max_concurrency = max(1, max_concurrency)
        self.stale_processing_seconds = max(1, stale_processing_seconds)

        self._consumer: AIOKafkaConsumer | None = None
        self._dlq_producer: AIOKafkaProducer | None = None
        self._running = False
        self._task: asyncio.Task | None = None
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._in_flight_tasks: set[asyncio.Task] = set()
        self._rebalance_active: bool = False

        self.connected: bool = False
        self.owned_partitions: set[TopicPartition] = set()
        self.assigned_partitions: list[str] = []
        self.rebalance_count: int = 0
        self.skipped_unowned_commits: int = 0

        self.started_at_monotonic: float | None = None
        self.last_processed_at: str | None = None
        self.last_failure_at: str | None = None
        self.last_failure_error: str | None = None
        self.processed_count: int = 0
        self.duplicate_count: int = 0
        self.failed_count: int = 0
        self.retry_count: int = 0
        self.dlq_count: int = 0
        self._latency_sum_ms: float = 0.0
        self._latency_samples: int = 0
        self.last_latency_ms: float | None = None

    @property
    def status(self) -> str:
        if self._running and self._task and not self._task.done():
            return "RUNNING" if self.connected else "DEGRADED"
        return "STOPPED"

    @property
    def healthy(self) -> bool:
        return self.status == "RUNNING" and self.connected

    def is_partition_owned(self, tp: TopicPartition) -> bool:
        if not self._consumer:
            return False
        if self._rebalance_active:
            return tp in self.owned_partitions
        return True

    async def wait_for_in_flight(self, timeout: float = 5.0) -> None:
        if not self._in_flight_tasks:
            return
        pending = [t for t in self._in_flight_tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=timeout)

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        dlq_producer = AIOKafkaProducer(
            bootstrap_servers=self.bootstrap_servers,
            acks="all",
        )
        consumer = AIOKafkaConsumer(
            *self.topics,
            bootstrap_servers=self.bootstrap_servers,
            group_id=self.consumer_group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
        try:
            await dlq_producer.start()
            consumer.subscribe(self.topics, listener=_RebalanceTracker(self))
            await consumer.start()
        except Exception:
            try:
                await consumer.stop()
            except Exception:
                pass
            try:
                await dlq_producer.stop()
            except Exception:
                pass
            self.connected = False
            self.last_failure_at = utc_now().isoformat()
            self.last_failure_error = "Failed to start Kafka consumer or DLQ producer."
            raise

        self._dlq_producer = dlq_producer
        self._consumer = consumer
        self.connected = True
        self._running = True
        self.started_at_monotonic = time.monotonic()
        self._task = asyncio.create_task(self._consume_loop())
        logger.info("Started Kafka consumer group=%s topics=%s", self.consumer_group, self.topics)

    async def stop(self, drain_timeout: float = 5.0) -> None:
        self._running = False
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=drain_timeout)
            except asyncio.TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass
            self._task = None

        await self.wait_for_in_flight(timeout=drain_timeout)

        if self._consumer:
            try:
                await self._consumer.stop()
            finally:
                self._consumer = None
                self.connected = False
                self.owned_partitions.clear()
                self.assigned_partitions = []
                self._rebalance_active = False
        if self._dlq_producer:
            try:
                await self._dlq_producer.stop()
            finally:
                self._dlq_producer = None
        logger.info("Stopped Kafka consumer group=%s", self.consumer_group)

    async def _process_partition_messages(self, tp: TopicPartition, messages: list) -> None:
        async with self._semaphore:
            for msg in messages:
                if not self._running:
                    break
                if not self.is_partition_owned(tp):
                    break
                await self.process_message(msg, tp)

    async def _consume_loop(self) -> None:
        assert self._consumer is not None
        err_streak = 0
        while self._running:
            try:
                batch = await self._consumer.getmany(timeout_ms=500, max_records=20)
                self.connected = True
                err_streak = 0
                if not batch:
                    continue
                partition_tasks = []
                for tp, messages in batch.items():
                    t = asyncio.create_task(self._process_partition_messages(tp, messages))
                    self._in_flight_tasks.add(t)
                    t.add_done_callback(self._in_flight_tasks.discard)
                    partition_tasks.append(t)
                if partition_tasks:
                    await asyncio.gather(*partition_tasks)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.connected = False
                err_streak += 1
                self.last_failure_at = utc_now().isoformat()
                self.last_failure_error = str(exc) or exc.__class__.__name__
                logger.exception("Consumer loop error in %s", self.consumer_group)
                await asyncio.sleep(min(5.0, 0.5 * (2 ** min(err_streak - 1, 3))))

    def _execute_db_tx(
        self,
        *,
        envelope: dict,
        topic: str,
        partition: int,
        offset: int,
    ) -> str:
        """Claim PROCESSING lease, run business handler, and mark COMPLETED atomically in one DB tx."""
        event_id = str(envelope["event_id"])
        now = utc_now()
        stale_cutoff = now - timedelta(seconds=self.stale_processing_seconds)

        with database.SessionLocal() as db:
            existing = db.scalar(
                select(ConsumerProcessedEvent).where(
                    ConsumerProcessedEvent.consumer_group == self.consumer_group,
                    ConsumerProcessedEvent.event_id == event_id,
                )
            )
            if existing:
                if existing.processing_status == "COMPLETED":
                    return "DUPLICATE"
                if existing.processing_status == "PROCESSING":
                    existing_ts = existing.processed_at
                    if existing_ts.tzinfo is None and stale_cutoff.tzinfo is not None:
                        stale_cmp = stale_cutoff.replace(tzinfo=None)
                    elif existing_ts.tzinfo is not None and stale_cutoff.tzinfo is None:
                        stale_cmp = stale_cutoff.replace(tzinfo=existing_ts.tzinfo)
                    else:
                        stale_cmp = stale_cutoff
                    if existing_ts > stale_cmp:
                        raise RuntimeError(
                            f"Event {event_id} is actively PROCESSING in group {self.consumer_group}."
                        )
                    # Stale PROCESSING lease -> atomically reclaim it
                    res = db.execute(
                        update(ConsumerProcessedEvent)
                        .where(
                            ConsumerProcessedEvent.id == existing.id,
                            ConsumerProcessedEvent.processing_status == "PROCESSING",
                        )
                        .values(
                            topic=topic,
                            partition=partition,
                            offset=offset,
                            processed_at=now,
                            error_detail=None,
                        )
                    )
                    if res.rowcount != 1:
                        db.rollback()
                        return "DUPLICATE"
                    record = db.get(ConsumerProcessedEvent, existing.id)
                else:
                    # FAILED / RECOVERABLE state -> transition back to PROCESSING
                    existing.processing_status = "PROCESSING"
                    existing.topic = topic
                    existing.partition = partition
                    existing.offset = offset
                    existing.processed_at = now
                    existing.error_detail = None
                    record = existing
            else:
                record = ConsumerProcessedEvent(
                    id=f"cpe_{uuid.uuid4().hex[:12]}",
                    consumer_group=self.consumer_group,
                    event_id=event_id,
                    topic=topic,
                    partition=partition,
                    offset=offset,
                    processing_status="PROCESSING",
                    processed_at=now,
                )
                db.add(record)
                try:
                    db.flush()
                except IntegrityError:
                    db.rollback()
                    return "DUPLICATE"

            try:
                self.handler(db, envelope)
                assert record is not None
                record.processing_status = "COMPLETED"
                record.processed_at = utc_now()
                record.error_detail = None
                db.commit()
                return "COMPLETED"
            except Exception:
                # Never treat a handler IntegrityError (e.g. concurrent upsert race)
                # as a duplicate event_id; roll back and raise for bounded retry/DLQ.
                db.rollback()
                raise

    async def _commit_offset_if_owned(self, tp: TopicPartition, next_offset: int) -> bool:
        if not self._consumer:
            return False
        if not self.is_partition_owned(tp):
            self.skipped_unowned_commits += 1
            logger.warning(
                "Skipped offset commit for unowned partition %s:%s in %s",
                tp.topic,
                tp.partition,
                self.consumer_group,
            )
            return False
        await self._consumer.commit({tp: next_offset})
        return True

    async def process_message(self, msg, tp: TopicPartition) -> str:
        t0 = time.monotonic()
        # 1. Validate envelope & schema version
        try:
            envelope = validate_event_envelope(msg.value)
        except EnvelopeValidationError as val_err:
            self.failed_count += 1
            self.last_failure_at = utc_now().isoformat()
            self.last_failure_error = str(val_err)
            await self._send_to_dlq(
                raw_value=msg.value,
                event_id="unknown",
                topic=msg.topic,
                partition=msg.partition,
                offset=msg.offset,
                reason=str(val_err),
                retry_count=0,
            )
            await self._commit_offset_if_owned(tp, msg.offset + 1)
            return "DLQ"

        # 2. Bounded retries for handler/DB execution
        last_err = ""
        for attempt in range(self.retry_limit):
            try:
                result = await asyncio.to_thread(
                    self._execute_db_tx,
                    envelope=envelope,
                    topic=msg.topic,
                    partition=msg.partition,
                    offset=msg.offset,
                )
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                self.last_latency_ms = round(elapsed_ms, 2)
                self._latency_sum_ms += elapsed_ms
                self._latency_samples += 1

                if result == "DUPLICATE":
                    self.duplicate_count += 1
                else:
                    self.processed_count += 1
                    metrics.inc(
                        "recon_events_consumed_total",
                        labels={"consumer_group": self.consumer_group, "outcome": "ok"},
                    )
                    log_operational_event(
                        service="recon.kafka.consumer",
                        event="kafka_event_consumed",
                        correlation_id=envelope.get("correlation_id") if isinstance(envelope, dict) else None,
                        worker_id=self.consumer_group,
                        outcome="consumed",
                        details={"topic": msg.topic},
                    )
                    self.last_processed_at = utc_now().isoformat()

                # Commit Kafka offset ONLY after durable DB commit AND only if partition is still owned
                await self._commit_offset_if_owned(tp, msg.offset + 1)
                return result
            except Exception as exc:
                last_err = str(exc) or exc.__class__.__name__
                self.last_failure_at = utc_now().isoformat()
                self.last_failure_error = last_err
                if attempt + 1 < self.retry_limit:
                    self.retry_count += 1
                    await asyncio.sleep(0.1 * (2**attempt) + random.uniform(0, 0.05))

        # 3. Exhausted retries -> route poison/unprocessed message to recon.dlq.events & commit offset
        self.failed_count += 1
        await self._send_to_dlq(
            raw_value=msg.value,
            event_id=str(envelope.get("event_id", "unknown")),
            topic=msg.topic,
            partition=msg.partition,
            offset=msg.offset,
            reason=last_err,
            retry_count=self.retry_limit,
        )
        await self._commit_offset_if_owned(tp, msg.offset + 1)
        return "DLQ"

    async def _send_to_dlq(
        self,
        *,
        raw_value: bytes | None,
        event_id: str,
        topic: str,
        partition: int,
        offset: int,
        reason: str,
        retry_count: int,
    ) -> None:
        raw_text = raw_value.decode("utf-8", errors="replace") if raw_value else None
        now = utc_now()
        dlq_payload = {
            "event_id": event_id,
            "consumer_group": self.consumer_group,
            "original_topic": topic,
            "original_partition": partition,
            "original_offset": offset,
            "failure_reason": reason,
            "retry_count": retry_count,
            "failed_at": now.isoformat(),
            "raw_payload": raw_text,
        }
        # Publish to Kafka DLQ first; if broker is unavailable, raise so caller does not commit original offset
        if self._dlq_producer:
            await self._dlq_producer.send_and_wait(
                "recon.dlq.events",
                value=json.dumps(dlq_payload).encode("utf-8"),
                key=event_id.encode("utf-8"),
            )
        self.dlq_count += 1

        # Best-effort durable DB record for operator inspection & replay (skip silently if DB itself is down)
        try:
            with database.SessionLocal() as db:
                db.add(
                    KafkaDlqEvent(
                        id=f"dlq_{uuid.uuid4().hex[:12]}",
                        event_id=event_id,
                        consumer_group=self.consumer_group,
                        original_topic=topic,
                        original_partition=partition,
                        original_offset=offset,
                        failure_reason=reason,
                        retry_count=retry_count,
                        raw_payload=raw_text,
                        status="PENDING",
                        failed_at=now,
                        replay_count=0,
                    )
                )
                db.commit()
        except Exception:
            logger.warning("Could not persist KafkaDlqEvent to DB (Kafka DLQ still published).")

    def replay_dlq_envelope(self, dlq_record: dict) -> str:
        raw_str = dlq_record.get("raw_payload")
        if not raw_str:
            raise EnvelopeValidationError("DLQ record has no raw_payload to replay.")
        envelope = validate_event_envelope(raw_str.encode("utf-8"))
        return self._execute_db_tx(
            envelope=envelope,
            topic=dlq_record.get("original_topic", "recon.dlq.events"),
            partition=int(dlq_record.get("original_partition", 0)),
            offset=int(dlq_record.get("original_offset", 0)),
        )

    def recover_stale_processing_records(self, stale_after_seconds: int | None = None) -> int:
        threshold = stale_after_seconds if stale_after_seconds is not None else self.stale_processing_seconds
        cutoff = utc_now() - timedelta(seconds=max(1, threshold))
        with database.SessionLocal() as db:
            rows = db.scalars(
                select(ConsumerProcessedEvent).where(
                    ConsumerProcessedEvent.consumer_group == self.consumer_group,
                    ConsumerProcessedEvent.processing_status == "PROCESSING",
                )
            ).all()
            recovered = 0
            for row in rows:
                ts = row.processed_at
                cmp_cutoff = cutoff.replace(tzinfo=None) if ts.tzinfo is None else cutoff
                if ts <= cmp_cutoff:
                    row.processing_status = "FAILED_STALE"
                    row.error_detail = "Recovered stale PROCESSING lease."
                    recovered += 1
            if recovered:
                db.commit()
            return recovered

    def count_stale_processing_records(self) -> int | None:
        cutoff = utc_now() - timedelta(seconds=self.stale_processing_seconds)
        try:
            with database.SessionLocal() as db:
                rows = db.scalars(
                    select(ConsumerProcessedEvent).where(
                        ConsumerProcessedEvent.consumer_group == self.consumer_group,
                        ConsumerProcessedEvent.processing_status == "PROCESSING",
                    )
                ).all()
                cnt = 0
                for row in rows:
                    ts = row.processed_at
                    cmp_cutoff = cutoff.replace(tzinfo=None) if ts.tzinfo is None else cutoff
                    if ts <= cmp_cutoff:
                        cnt += 1
                return cnt
        except Exception:
            return None

    async def compute_lag(self) -> int | None:
        if not self._consumer or not self.connected or not self.owned_partitions:
            return None
        try:
            tps = list(self.owned_partitions)
            end_offsets = await self._consumer.end_offsets(tps)
            total_lag = 0
            for tp in tps:
                end_off = end_offsets.get(tp)
                if end_off is None:
                    return None
                pos = await self._consumer.position(tp)
                total_lag += max(0, int(end_off) - int(pos))
            return total_lag
        except Exception:
            return None

    def health_snapshot(self, *, lag: int | None = None) -> dict:
        throughput_eps: float | None = None
        if self.started_at_monotonic is not None:
            elapsed = time.monotonic() - self.started_at_monotonic
            if elapsed > 0:
                throughput_eps = round(self.processed_count / elapsed, 3)

        avg_latency_ms: float | None = (
            round(self._latency_sum_ms / self._latency_samples, 2)
            if self._latency_samples > 0
            else None
        )

        return {
            "consumer_group": self.consumer_group,
            "topics": self.topics,
            "connected": self.connected,
            "healthy": self.healthy,
            "status": self.status,
            "assigned_partitions": self.assigned_partitions,
            "rebalance_count": self.rebalance_count,
            "skipped_unowned_commits": self.skipped_unowned_commits,
            "lag": lag,
            "last_processed_at": self.last_processed_at,
            "last_failure_at": self.last_failure_at,
            "last_failure_error": self.last_failure_error,
            "processed_count": self.processed_count,
            "duplicate_count": self.duplicate_count,
            "failed_count": self.failed_count,
            "retry_count": self.retry_count,
            "dlq_count": self.dlq_count,
            "throughput_eps": throughput_eps,
            "avg_latency_ms": avg_latency_ms,
            "last_latency_ms": self.last_latency_ms,
            "stale_processing_count": self.count_stale_processing_records(),
        }


class ReconKafkaConsumerManager:
    def __init__(self):
        self.consumers = [
            ReconKafkaConsumer(
                consumer_group="recon-incident-investigation",
                topics=["recon.transactions.events", "recon.orders.events"],
                handler=_handle_incident_investigation,
            ),
            ReconKafkaConsumer(
                consumer_group="recon-analytics",
                topics=["recon.transactions.events", "recon.orders.events", "recon.recoveries.events"],
                handler=_handle_analytics,
            ),
            ReconKafkaConsumer(
                consumer_group="recon-notifications",
                topics=["recon.transactions.events", "recon.orders.events", "recon.recoveries.events"],
                handler=_handle_notifications,
            ),
        ]

    async def start_all(self) -> None:
        started: list[ReconKafkaConsumer] = []
        try:
            for c in self.consumers:
                await c.start()
                started.append(c)
        except Exception:
            for c in reversed(started):
                try:
                    await c.stop()
                except Exception:
                    logger.exception("Error stopping consumer %s after partial start failure", c.consumer_group)
            raise

    async def stop_all(self) -> None:
        for c in self.consumers:
            await c.stop()

    def get_consumer(self, consumer_group: str) -> ReconKafkaConsumer | None:
        for c in self.consumers:
            if c.consumer_group == consumer_group:
                return c
        return None

    async def get_health_async(self) -> list[dict]:
        snapshots = []
        for c in self.consumers:
            lag = await c.compute_lag()
            snapshots.append(c.health_snapshot(lag=lag))
        return snapshots

    def get_health(self) -> list[dict]:
        return [c.health_snapshot(lag=None) for c in self.consumers]


kafka_consumer_manager = ReconKafkaConsumerManager()
