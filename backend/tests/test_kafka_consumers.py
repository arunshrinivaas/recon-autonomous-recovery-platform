import asyncio
import json
from types import SimpleNamespace
from decimal import Decimal
import os
from unittest.mock import AsyncMock

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
import pytest
from sqlalchemy import func, select

from backend.app.database import utc_now
from backend.app.models.consumer_idempotency import (
    ConsumerProcessedEvent,
    NotificationRecord,
    OperationalAnalytic,
)
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.services.kafka_consumer import (
    EnvelopeValidationError,
    ReconKafkaConsumer,
    _handle_analytics,
    _handle_incident_investigation,
    _handle_notifications,
    validate_event_envelope,
)
from backend.app.services.kafka_publisher import KafkaOutboxPublisher
from backend.app.services.kafka_topics import ensure_recon_topics
from backend.app.services.outbox_service import OutboxService


def _fake_msg(value: bytes | None, topic: str = "recon.transactions.events", partition: int = 0, offset: int = 1):
    return SimpleNamespace(value=value, topic=topic, partition=partition, offset=offset)


def test_envelope_validation_and_dlq_routing_for_invalid_and_unsupported_schema(db_session):
    with pytest.raises(EnvelopeValidationError):
        validate_event_envelope(b"not-json")
    with pytest.raises(EnvelopeValidationError):
        validate_event_envelope(json.dumps({"event_id": "e1"}).encode("utf-8"))
    with pytest.raises(EnvelopeValidationError):
        validate_event_envelope(
            json.dumps({
                "event_id": "e1",
                "event_type": "TRANSACTION_INGESTED",
                "schema_version": "9.9",
                "aggregate_id": "txn_1",
            }).encode("utf-8")
        )

    dlq_sent = []

    async def fake_dlq_send(topic, value, key):
        dlq_sent.append((topic, json.loads(value.decode("utf-8"))))

    c = ReconKafkaConsumer(
        consumer_group="test-cg",
        topics=["recon.transactions.events"],
        handler=_handle_analytics,
        retry_limit=2,
    )
    c._consumer = AsyncMock()
    c._consumer.commit = AsyncMock()
    c._dlq_producer = AsyncMock()
    c._dlq_producer.send_and_wait = AsyncMock(side_effect=fake_dlq_send)

    tp = TopicPartition("recon.transactions.events", 0)
    # Invalid JSON -> DLQ + offset committed
    res1 = asyncio.run(c.process_message(_fake_msg(b"{bad", offset=10), tp))
    assert res1 == "DLQ"
    # Unsupported schema -> DLQ + offset committed
    res2 = asyncio.run(
        c.process_message(
            _fake_msg(
                json.dumps({
                    "event_id": "e_bad_ver",
                    "event_type": "TRANSACTION_INGESTED",
                    "schema_version": "2.0",
                    "aggregate_id": "txn_1",
                }).encode("utf-8"),
                offset=11,
            ),
            tp,
        )
    )
    assert res2 == "DLQ"
    assert c.dlq_count == 2
    assert len(dlq_sent) == 2
    assert dlq_sent[1][0] == "recon.dlq.events"
    assert dlq_sent[1][1]["original_offset"] == 11


def test_crash_before_commit_dlq_and_crash_after_commit_redelivery(db_session):
    # 1. Handler crash before DB commit -> retries exhausted -> DLQ, zero idempotency records
    def failing_handler(db, env):
        raise RuntimeError("Transient DB failure")

    dlq_records = []

    async def capture_dlq(topic, value, key):
        dlq_records.append(json.loads(value.decode("utf-8")))

    c_fail = ReconKafkaConsumer(
        consumer_group="cg-fail",
        topics=["recon.transactions.events"],
        handler=failing_handler,
        retry_limit=2,
    )
    c_fail._consumer = AsyncMock()
    c_fail._consumer.commit = AsyncMock()
    c_fail._dlq_producer = AsyncMock()
    c_fail._dlq_producer.send_and_wait = AsyncMock(side_effect=capture_dlq)

    valid_env = json.dumps({
        "event_id": "evt_crash_1",
        "event_type": "TRANSACTION_INGESTED",
        "schema_version": "1.0",
        "aggregate_id": "txn_c1",
        "payload": {"transaction_id": "txn_c1"},
    }).encode("utf-8")

    tp = TopicPartition("recon.transactions.events", 0)
    assert asyncio.run(c_fail.process_message(_fake_msg(valid_env, offset=5), tp)) == "DLQ"
    assert c_fail.failed_count == 1
    assert db_session.scalar(select(func.count()).select_from(ConsumerProcessedEvent)) == 0

    # 2. Crash after DB commit but before offset commit -> redelivery is idempotent
    c_ok = ReconKafkaConsumer(
        consumer_group="cg-analytics-iso",
        topics=["recon.transactions.events"],
        handler=_handle_analytics,
        retry_limit=1,
    )
    c_ok._consumer = AsyncMock()
    # First commit raises (simulating crash after DB commit, before offset commit)
    c_ok._consumer.commit = AsyncMock(side_effect=[RuntimeError("network blip"), None])
    c_ok._dlq_producer = AsyncMock()

    res_crash = asyncio.run(c_ok.process_message(_fake_msg(valid_env, offset=6), tp))
    assert res_crash == "DLQ"  # commit failed on attempt 0

    # DB commit succeeded once
    assert db_session.scalar(
        select(OperationalAnalytic.metric_value).where(
            OperationalAnalytic.metric_key == "events_processed_total"
        )
    ) == 1

    # Redelivery after restart sees COMPLETED -> skips business mutation -> commits offset
    c_ok._consumer.commit = AsyncMock()
    res_redeliver = asyncio.run(c_ok.process_message(_fake_msg(valid_env, offset=6), tp))
    assert res_redeliver == "DUPLICATE"
    assert c_ok.duplicate_count == 1
    assert db_session.scalar(
        select(OperationalAnalytic.metric_value).where(
            OperationalAnalytic.metric_key == "events_processed_total"
        )
    ) == 1

    # 3. Replay DLQ record safely with idempotency
    replay_status = c_ok.replay_dlq_envelope(dlq_records[0])
    assert replay_status == "DUPLICATE"


def test_real_kafka_end_to_end_pipeline_and_no_duplicates(db_session):
    if os.getenv("RECON_RUN_KAFKA_TESTS") != "1":
        pytest.skip("Real Kafka consumer E2E requires RECON_RUN_KAFKA_TESTS=1")

    bootstrap = os.getenv("RECON_KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")

    async def run_e2e():
        import uuid

        run_id = uuid.uuid4().hex[:8]
        await ensure_recon_topics(bootstrap, partitions=3, replication_factor=1)

        pub = KafkaOutboxPublisher(
            bootstrap_servers=bootstrap,
            client_id="recon-e2e-pub",
            publish_timeout=5.0,
            retry_limit=3,
            poll_interval_seconds=60.0,
        )
        c_inc = ReconKafkaConsumer(
            consumer_group=f"recon-inc-e2e-{run_id}",
            topics=["recon.transactions.events"],
            handler=_handle_incident_investigation,
            bootstrap_servers=bootstrap,
        )
        c_ana = ReconKafkaConsumer(
            consumer_group=f"recon-ana-e2e-{run_id}",
            topics=["recon.transactions.events"],
            handler=_handle_analytics,
            bootstrap_servers=bootstrap,
        )
        c_ntf = ReconKafkaConsumer(
            consumer_group=f"recon-ntf-e2e-{run_id}",
            topics=["recon.transactions.events"],
            handler=_handle_notifications,
            bootstrap_servers=bootstrap,
        )

        await pub.start()
        await c_inc.start()
        await c_ana.start()
        await c_ntf.start()
        try:
            # Ingest an anomalous Indian UPI transaction (no order -> MISSING_ORDER)
            txn_e2e_id = f"txn_e2e_{run_id}"
            mref_e2e = f"ORD-E2E-{run_id.upper()}"
            _, evt, _ = OutboxService(db_session).ingest_transaction(
                txn_id=txn_e2e_id,
                provider_transaction_id=f"pay_e2e_{run_id}",
                merchant_reference=mref_e2e,
                amount=Decimal("11543.59"),
                currency="INR",
                payment_status="SUCCEEDED",
            )

            # Publish outbox event to real Kafka
            published = await pub.publish_pending_batch(limit=10)
            assert published == 1

            # Wait for all 3 consumer groups to process the event
            for _ in range(80):
                db_session.expire_all()
                has_e2e_inc = db_session.scalar(
                    select(Incident.id).where(Incident.transaction_id == txn_e2e_id)
                )
                has_e2e_ntf = db_session.scalar(
                    select(NotificationRecord.id).where(NotificationRecord.event_id == evt.id)
                )
                if (
                    c_inc.processed_count >= 1
                    and c_ana.processed_count >= 1
                    and c_ntf.processed_count >= 1
                    and has_e2e_inc
                    and has_e2e_ntf
                ):
                    break
                await asyncio.sleep(0.25)

            assert c_inc.processed_count >= 1
            assert c_ana.processed_count >= 1
            assert c_ntf.processed_count >= 1

            # Send duplicate message with same event_id directly to Kafka to verify deduplication
            dup_prod = AIOKafkaProducer(bootstrap_servers=bootstrap, acks="all")
            await dup_prod.start()
            try:
                dup_env = json.dumps({
                    "event_id": evt.id,
                    "event_type": "TRANSACTION_INGESTED",
                    "schema_version": "1.0",
                    "aggregate_id": txn_e2e_id,
                    "transaction_id": txn_e2e_id,
                    "correlation_id": mref_e2e,
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"transaction_id": txn_e2e_id},
                }).encode("utf-8")
                await dup_prod.send_and_wait(
                    "recon.transactions.events", value=dup_env, key=txn_e2e_id.encode("utf-8")
                )
            finally:
                await dup_prod.stop()

            for _ in range(30):
                if c_ntf.duplicate_count >= 1 and c_inc.duplicate_count >= 1:
                    break
                await asyncio.sleep(0.25)

            assert c_inc.duplicate_count >= 1
            assert c_ntf.duplicate_count >= 1
            assert c_inc.health_snapshot()["connected"] is True
        finally:
            await c_inc.stop()
            await c_ana.stop()
            await c_ntf.stop()
            await pub.stop()

        db_session.expire_all()
        # Verify exactly 1 Incident (AWAITING_APPROVAL), 1 Recovery (PENDING — never auto-executed), 1 Notification
        incs = db_session.scalars(select(Incident).where(Incident.transaction_id == txn_e2e_id)).all()
        assert len(incs) == 1
        assert incs[0].status == "AWAITING_APPROVAL"
        assert incs[0].rca_json is not None
        recs = db_session.scalars(select(Recovery).where(Recovery.incident_id == incs[0].id)).all()
        assert len(recs) == 1
        assert recs[0].approval_status == "PENDING"
        assert recs[0].execution_status == "NOT_STARTED"
        notifs = db_session.scalars(
            select(NotificationRecord).where(NotificationRecord.event_id == evt.id)
        ).all()
        assert len(notifs) == 1

    asyncio.run(run_e2e())
