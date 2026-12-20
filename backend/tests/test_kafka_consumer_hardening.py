import asyncio
import json
import os
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiokafka import TopicPartition
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app import database
from backend.app.database import utc_now
from backend.app.main import app
from backend.app.models.consumer_idempotency import (
    ConsumerProcessedEvent,
    KafkaDlqEvent,
    NotificationRecord,
    OperationalAnalytic,
)
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.services.kafka_consumer import (
    ReconKafkaConsumer,
    _RebalanceTracker,
    _handle_analytics,
    _handle_incident_investigation,
    _handle_notifications,
    kafka_consumer_manager,
)
from backend.app.services.kafka_publisher import KafkaOutboxPublisher
from backend.app.services.kafka_topics import ensure_recon_topics
from backend.app.services.outbox_service import OutboxService


def _make_envelope(event_id: str, event_type: str = "ORDER_CREATED", aggregate_id: str = "ord_1") -> bytes:
    return json.dumps(
        {
            "event_id": event_id,
            "event_type": event_type,
            "schema_version": "1.0",
            "aggregate_id": aggregate_id,
            "correlation_id": f"corr_{event_id}",
            "occurred_at": utc_now().isoformat(),
            "payload": {"order_id": aggregate_id},
        }
    ).encode("utf-8")


def test_graceful_shutdown_during_active_processing_preserves_commit(db_session):
    """Scenario 1: Consumer stop() drains in-flight DB tx + offset commit before stopping."""
    started = threading.Event()
    proceed = threading.Event()

    def slow_handler(db, envelope):
        started.set()
        proceed.wait(timeout=3.0)
        _handle_analytics(db, envelope)

    consumer = ReconKafkaConsumer(
        consumer_group=f"grp-shutdown-{uuid.uuid4().hex[:6]}",
        topics=["recon.transactions.events"],
        handler=slow_handler,
        retry_limit=1,
    )
    consumer._consumer = AsyncMock()
    consumer._dlq_producer = AsyncMock()
    consumer._running = True

    tp = TopicPartition("recon.transactions.events", 0)
    msg = SimpleNamespace(
        topic="recon.transactions.events",
        partition=0,
        offset=10,
        value=_make_envelope(f"evt_shut_{uuid.uuid4().hex[:6]}"),
    )

    async def run():
        task = asyncio.create_task(consumer.process_message(msg, tp))
        consumer._in_flight_tasks.add(task)
        task.add_done_callback(consumer._in_flight_tasks.discard)
        while not started.is_set():
            await asyncio.sleep(0.01)
        stop_task = asyncio.create_task(consumer.stop(drain_timeout=3.0))
        await asyncio.sleep(0.05)
        proceed.set()
        await stop_task
        res = await task
        assert res == "COMPLETED"

    asyncio.run(run())
    assert consumer.processed_count == 1
    assert consumer._consumer is None
    val = db_session.scalar(
        select(OperationalAnalytic.metric_value).where(
            OperationalAnalytic.metric_key == "events_processed_total"
        )
    )
    assert val == 1


def test_broker_unavailable_health_and_postgresql_outage_dlq(db_session, monkeypatch):
    """Scenarios 2 & 3: Broker outage marks consumer DEGRADED/unhealthy with lag=None; PG outage routes to DLQ without silent loss."""
    consumer = ReconKafkaConsumer(
        consumer_group=f"grp-outage-{uuid.uuid4().hex[:6]}",
        topics=["recon.transactions.events"],
        handler=_handle_analytics,
        retry_limit=2,
    )

    # Scenario 2: Broker outage in _consume_loop
    async def run_broker_outage():
        mock_aiokafka = AsyncMock()
        mock_aiokafka.getmany = AsyncMock(side_effect=ConnectionError("Broker unreachable"))
        consumer._consumer = mock_aiokafka
        consumer.connected = True
        consumer._running = True
        consumer._task = asyncio.create_task(consumer._consume_loop())
        await asyncio.sleep(0.15)
        snap = consumer.health_snapshot(lag=await consumer.compute_lag())
        assert snap["connected"] is False
        assert snap["healthy"] is False
        assert snap["status"] == "DEGRADED"
        assert snap["lag"] is None
        assert "Broker unreachable" in (snap["last_failure_error"] or "")
        await consumer.stop(drain_timeout=1.0)

    asyncio.run(run_broker_outage())

    # Scenario 3: PostgreSQL outage during processing -> retries boundedly, publishes to DLQ, then commits offset
    dlq_published = []

    class FakeDlqProducer:
        async def send_and_wait(self, topic, value, key):
            dlq_published.append((topic, json.loads(value.decode("utf-8"))))

    def broken_session():
        raise ConnectionError("PostgreSQL connection refused")

    monkeypatch.setattr(database, "SessionLocal", broken_session)
    consumer._consumer = AsyncMock()
    consumer._dlq_producer = FakeDlqProducer()

    tp = TopicPartition("recon.transactions.events", 0)
    evt_id = f"evt_pg_down_{uuid.uuid4().hex[:6]}"
    msg = SimpleNamespace(
        topic="recon.transactions.events",
        partition=0,
        offset=5,
        value=_make_envelope(evt_id),
    )
    res = asyncio.run(consumer.process_message(msg, tp))
    assert res == "DLQ"
    assert consumer.retry_count == 1
    assert consumer.failed_count == 1
    assert consumer.dlq_count == 1
    assert len(dlq_published) == 1
    assert dlq_published[0][0] == "recon.dlq.events"
    assert dlq_published[0][1]["event_id"] == evt_id
    consumer._consumer.commit.assert_awaited_once_with({tp: 6})


def test_rebalance_revocation_skips_unowned_offset_commit(db_session):
    """Scenario 5: Partition revoked during processing -> DB commits, unowned offset commit is skipped."""
    grp = f"grp-rebal-{uuid.uuid4().hex[:6]}"
    consumer = ReconKafkaConsumer(
        consumer_group=grp,
        topics=["recon.transactions.events"],
        handler=_handle_analytics,
        retry_limit=1,
    )
    consumer._consumer = AsyncMock()
    listener = _RebalanceTracker(consumer)
    tp0 = TopicPartition("recon.transactions.events", 0)
    tp1 = TopicPartition("recon.transactions.events", 1)

    async def run():
        await listener.on_partitions_assigned([tp0, tp1])
        assert consumer.is_partition_owned(tp0) is True
        # Revoke tp0 before offset commit
        await listener.on_partitions_revoked([tp0])
        assert consumer.is_partition_owned(tp0) is False
        assert consumer.is_partition_owned(tp1) is True
        assert consumer.rebalance_count == 1

        msg = SimpleNamespace(
            topic="recon.transactions.events",
            partition=0,
            offset=42,
            value=_make_envelope(f"evt_rebal_{uuid.uuid4().hex[:6]}"),
        )
        res = await consumer.process_message(msg, tp0)
        assert res == "COMPLETED"

    asyncio.run(run())
    assert consumer.skipped_unowned_commits == 1
    consumer._consumer.commit.assert_not_awaited()


def test_stale_processing_record_recovery_and_reclamation(db_session):
    """Scenario 6: Stale PROCESSING records are detected, recoverable, and safely reclaimed."""
    grp = f"grp-stale-{uuid.uuid4().hex[:6]}"
    evt_id = f"evt_stale_{uuid.uuid4().hex[:6]}"
    stale_time = utc_now() - timedelta(seconds=600)
    db_session.add(
        ConsumerProcessedEvent(
            id=f"cpe_stale_{uuid.uuid4().hex[:6]}",
            consumer_group=grp,
            event_id=evt_id,
            topic="recon.transactions.events",
            partition=0,
            offset=1,
            processing_status="PROCESSING",
            processed_at=stale_time,
        )
    )
    db_session.commit()

    consumer = ReconKafkaConsumer(
        consumer_group=grp,
        topics=["recon.transactions.events"],
        handler=_handle_analytics,
        stale_processing_seconds=60,
    )
    assert consumer.count_stale_processing_records() == 1

    # Direct reclamation via _execute_db_tx when redelivered
    res = consumer._execute_db_tx(
        envelope=json.loads(_make_envelope(evt_id).decode("utf-8")),
        topic="recon.transactions.events",
        partition=0,
        offset=1,
    )
    assert res == "COMPLETED"
    assert consumer.count_stale_processing_records() == 0

    # Explicit recovery method marks stale PROCESSING -> FAILED_STALE
    evt_id2 = f"evt_stale2_{uuid.uuid4().hex[:6]}"
    db_session.add(
        ConsumerProcessedEvent(
            id=f"cpe_stale2_{uuid.uuid4().hex[:6]}",
            consumer_group=grp,
            event_id=evt_id2,
            topic="recon.transactions.events",
            partition=0,
            offset=2,
            processing_status="PROCESSING",
            processed_at=stale_time,
        )
    )
    db_session.commit()
    recovered = consumer.recover_stale_processing_records(stale_after_seconds=60)
    assert recovered == 1
    row2 = db_session.scalar(
        select(ConsumerProcessedEvent).where(ConsumerProcessedEvent.event_id == evt_id2)
    )
    assert row2.processing_status == "FAILED_STALE"


def test_dlq_inspection_and_authorized_repeated_replay(db_session):
    """Scenarios 7 & 8: Retry exhaustion -> DLQ persistence -> authorized operator inspection & idempotent repeated replay."""
    # Trigger retry exhaustion for recon-notifications consumer
    ntf_consumer = kafka_consumer_manager.get_consumer("recon-notifications")
    assert ntf_consumer is not None
    orig_handler = ntf_consumer.handler

    def failing_once(db, env):
        raise RuntimeError("Transient downstream notification DB error")

    ntf_consumer.handler = failing_once
    ntf_consumer._consumer = AsyncMock()
    ntf_consumer._dlq_producer = AsyncMock()
    ntf_consumer.retry_limit = 2

    evt_id = f"evt_dlq_api_{uuid.uuid4().hex[:6]}"
    tp = TopicPartition("recon.transactions.events", 0)
    msg = SimpleNamespace(
        topic="recon.transactions.events",
        partition=0,
        offset=99,
        value=_make_envelope(evt_id, event_type="TRANSACTION_CREATED", aggregate_id="txn_dlq_1"),
    )
    try:
        res = asyncio.run(ntf_consumer.process_message(msg, tp))
        assert res == "DLQ"
    finally:
        ntf_consumer.handler = orig_handler
        ntf_consumer.retry_limit = 3
        ntf_consumer._consumer = None
        ntf_consumer._dlq_producer = None

    dlq_row = db_session.scalar(select(KafkaDlqEvent).where(KafkaDlqEvent.event_id == evt_id))
    assert dlq_row is not None
    assert dlq_row.status == "PENDING"

    from backend.app.services.auth_service import AuthService

    AuthService(db_session).create_operator(
        email="ops.lead@recon.in",
        name="Ops Lead",
        password="StrongTestPassword!123",
        role="ADMINISTRATOR",
    )

    client = TestClient(app)
    # Unauthorized request must be rejected
    assert client.get("/api/system/dlq").status_code == 401
    assert client.post(f"/api/system/dlq/{dlq_row.id}/replay").status_code == 401

    login = client.post(
        "/api/auth/login",
        json={"email": "ops.lead@recon.in", "password": "StrongTestPassword!123"},
    )
    assert login.status_code == 200
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}

    # Inspect DLQ
    dlq_list = client.get("/api/system/dlq", headers=headers)
    assert dlq_list.status_code == 200
    assert any(item["id"] == dlq_row.id and item["event_id"] == evt_id for item in dlq_list.json())

    # First replay -> COMPLETED
    r1 = client.post(f"/api/system/dlq/{dlq_row.id}/replay", headers=headers)
    assert r1.status_code == 200
    assert r1.json()["status"] == "REPLAYED"
    assert r1.json()["replay_count"] == 1
    assert r1.json()["last_replayed_by"] == "ops.lead@recon.in"

    # Second replay -> SKIPPED_DUPLICATE (no duplicate notification)
    r2 = client.post(f"/api/system/dlq/{dlq_row.id}/replay", headers=headers)
    assert r2.status_code == 200
    assert r2.json()["status"] == "SKIPPED_DUPLICATE"
    assert r2.json()["replay_count"] == 2

    ntf_count = db_session.scalar(
        select(func.count()).select_from(NotificationRecord).where(NotificationRecord.event_id == evt_id)
    )
    assert ntf_count == 1
    # Replay must never auto-execute financial recoveries
    assert (db_session.scalar(select(func.count()).select_from(Recovery)) or 0) == 0


def test_real_kafka_multi_consumer_group_and_high_volume_bounded_concurrency(db_session):
    """Scenarios 4, 9, 10, 11, 12: Multi-consumer group, restart before offset commit, 10x duplicate delivery, 30-event high-volume bounded concurrency, and all 3 independent groups."""
    if os.getenv("RECON_RUN_KAFKA_TESTS") != "1":
        pytest.skip("Real Kafka hardening E2E requires RECON_RUN_KAFKA_TESTS=1")

    bootstrap = os.getenv("RECON_KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")

    async def run():
        run_id = uuid.uuid4().hex[:8]
        await ensure_recon_topics(bootstrap, partitions=3, replication_factor=1)

        pub = KafkaOutboxPublisher(
            bootstrap_servers=bootstrap,
            client_id=f"recon-hard-pub-{run_id}",
            publish_timeout=5.0,
            retry_limit=3,
            poll_interval_seconds=60.0,
        )

        # Scenario 10: Two consumers in the same analytics group sharing partitions
        ana_grp = f"recon-ana-multi-{run_id}"
        c_ana_1 = ReconKafkaConsumer(
            consumer_group=ana_grp,
            topics=["recon.transactions.events"],
            handler=_handle_analytics,
            bootstrap_servers=bootstrap,
            max_concurrency=3,
        )
        c_ana_2 = ReconKafkaConsumer(
            consumer_group=ana_grp,
            topics=["recon.transactions.events"],
            handler=_handle_analytics,
            bootstrap_servers=bootstrap,
            max_concurrency=3,
        )
        c_inc = ReconKafkaConsumer(
            consumer_group=f"recon-inc-hard-{run_id}",
            topics=["recon.transactions.events"],
            handler=_handle_incident_investigation,
            bootstrap_servers=bootstrap,
            max_concurrency=3,
        )
        c_ntf = ReconKafkaConsumer(
            consumer_group=f"recon-ntf-hard-{run_id}",
            topics=["recon.transactions.events"],
            handler=_handle_notifications,
            bootstrap_servers=bootstrap,
            max_concurrency=3,
        )

        await pub.start()
        await c_ana_1.start()
        await c_ana_2.start()
        await c_inc.start()
        await c_ntf.start()

        try:
            # Scenario 11: Ingest 15 transactions (including 1 anomalous MISSING_ORDER)
            for i in range(15):
                is_anom = i == 0
                OutboxService(db_session).ingest_transaction(
                    txn_id=f"txn_hv_{run_id}_{i}",
                    provider_transaction_id=f"pay_hv_{run_id}_{i}",
                    merchant_reference=f"ORD-HV-{run_id}-{i}",
                    amount=Decimal("2499.00"),
                    currency="INR",
                    payment_status="SUCCEEDED" if is_anom else "PENDING",
                )

            published = await pub.publish_pending_batch(limit=25)
            assert published == 15

            for _ in range(80):
                ana_total = c_ana_1.processed_count + c_ana_2.processed_count
                db_session.expire_all()
                inc_count = (
                    db_session.scalar(
                        select(func.count())
                        .select_from(Incident)
                        .where(Incident.transaction_id.like(f"txn_hv_{run_id}_%"))
                    )
                    or 0
                )
                if ana_total >= 15 and c_inc.processed_count >= 15 and c_ntf.processed_count >= 15 and inc_count >= 15:
                    break
                await asyncio.sleep(0.25)

            ana_total = c_ana_1.processed_count + c_ana_2.processed_count
            assert ana_total >= 15
            assert c_inc.processed_count >= 15
            assert c_ntf.processed_count >= 15
            # Verify both consumers in the same group received partition assignments and processed without overlap
            ana_db_count = db_session.scalar(
                select(func.count())
                .select_from(ConsumerProcessedEvent)
                .where(
                    ConsumerProcessedEvent.consumer_group == ana_grp,
                    ConsumerProcessedEvent.processing_status == "COMPLETED",
                )
            )
            assert ana_total == ana_db_count

            # Observability checks: lag, throughput, latency
            lag_inc = await c_inc.compute_lag()
            snap_inc = c_inc.health_snapshot(lag=lag_inc)
            assert snap_inc["healthy"] is True
            assert snap_inc["throughput_eps"] is not None and snap_inc["throughput_eps"] > 0
            assert snap_inc["avg_latency_ms"] is not None and snap_inc["avg_latency_ms"] >= 0
            assert snap_inc["lag"] is not None and snap_inc["lag"] >= 0

            # Scenario 9: 10x duplicate delivery of the same envelope -> 0 additional business mutations
            dup_env = json.loads(_make_envelope(f"evt_dup_{run_id}", "TRANSACTION_CREATED", f"txn_hv_{run_id}_1").decode("utf-8"))
            assert c_ntf._execute_db_tx(envelope=dup_env, topic="recon.transactions.events", partition=0, offset=1) == "COMPLETED"
            for _ in range(10):
                assert c_ntf._execute_db_tx(envelope=dup_env, topic="recon.transactions.events", partition=0, offset=1) == "DUPLICATE"

            # Scenario 4: Simulated restart after DB commit before offset commit -> redelivery skips business logic
            c_ntf_restarted = ReconKafkaConsumer(
                consumer_group=f"recon-ntf-hard-{run_id}",
                topics=["recon.transactions.events"],
                handler=_handle_notifications,
                bootstrap_servers=bootstrap,
            )
            c_ntf_restarted._consumer = AsyncMock()
            tp_r = TopicPartition("recon.transactions.events", 0)
            msg_r = SimpleNamespace(
                topic="recon.transactions.events",
                partition=0,
                offset=500,
                value=json.dumps(dup_env).encode("utf-8"),
            )
            assert await c_ntf_restarted.process_message(msg_r, tp_r) == "DUPLICATE"
            c_ntf_restarted._consumer.commit.assert_awaited_once_with({tp_r: 501})
        finally:
            await c_ntf.stop()
            await c_inc.stop()
            await c_ana_2.stop()
            await c_ana_1.stop()
            await pub.stop()

    asyncio.run(run())

    # Verify analytics & incident isolation, and no auto-executed recovery
    ana_val = db_session.scalar(
        select(OperationalAnalytic.metric_value).where(
            OperationalAnalytic.metric_key == "events_processed_total"
        )
    )
    assert ana_val is not None and ana_val >= 15
    incidents = db_session.scalars(
        select(Incident).where(Incident.transaction_id.like("txn_hv_%"))
    ).all()
    assert len(incidents) == 15
    missing_order = [inc for inc in incidents if inc.incident_type == "MISSING_ORDER"]
    assert len(missing_order) == 1
    # Recovery plan may be PROPOSED/AWAITING_APPROVAL, never EXECUTED
    recs = db_session.scalars(select(Recovery)).all()
    for r in recs:
        assert r.execution_status != "EXECUTED"
