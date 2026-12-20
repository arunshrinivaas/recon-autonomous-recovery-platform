import asyncio
import json
from datetime import timedelta
from decimal import Decimal
import os
from unittest.mock import AsyncMock

from aiokafka import AIOKafkaConsumer
from pydantic import ValidationError
import pytest

from backend.app.config import Settings
from backend.app.database import utc_now
from backend.app.models.outbox import OutboxEvent
from backend.app.services.kafka_publisher import (
    KafkaOutboxPublisher,
    build_event_envelope,
)
from backend.app.services.kafka_topics import (
    RECON_TOPICS,
    ensure_recon_topics,
    route_topic,
    select_event_key,
)
from backend.app.services.outbox_service import OutboxService


def test_kafka_config_validation():
    with pytest.raises(ValidationError):
        Settings(event_bus_mode="invalid")
    with pytest.raises(ValidationError):
        Settings(event_bus_mode="kafka", kafka_bootstrap_servers="")
    s = Settings(event_bus_mode="kafka", kafka_bootstrap_servers="127.0.0.1:9092")
    assert s.event_bus_mode == "kafka"


def test_topic_routing_keys_and_envelope():
    assert route_topic("TRANSACTION_INGESTED") == "recon.transactions.events"
    assert route_topic("ORDER_CREATED") == "recon.orders.events"
    assert route_topic("RECOVERY_EXECUTED") == "recon.recoveries.events"
    assert route_topic("DLQ_FAILED") == "recon.dlq.events"

    now = utc_now()
    evt = OutboxEvent(
        id="out_test_1",
        event_type="TRANSACTION_INGESTED",
        aggregate_type="transaction",
        aggregate_id="txn_123",
        dedup_key="txn_ingest:pay_123",
        payload_json=json.dumps({"transaction_id": "txn_123", "correlation_id": "ORD-123"}),
        status="PENDING",
        created_at=now,
    )
    assert select_event_key(evt, {"transaction_id": "txn_123"}) == "txn_123"
    env = build_event_envelope(evt)
    assert env["event_id"] == "out_test_1"
    assert env["schema_version"] == "1.0"
    assert env["transaction_id"] == "txn_123"
    assert env["correlation_id"] == "ORD-123"


def test_publisher_retry_exhaustion_timeout_and_broker_unavailable(db_session):
    OutboxService(db_session).ingest_transaction(
        txn_id="txn_k_fail",
        provider_transaction_id="pay_k_fail",
        merchant_reference="ORD-K-FAIL",
        amount=Decimal("11543.59"),
        currency="INR",
        payment_status="SUCCEEDED",
    )

    # Broker unavailable (producer not started)
    pub = KafkaOutboxPublisher(retry_limit=2, publish_timeout=0.2)
    published = asyncio.run(pub.publish_pending_batch(limit=10))
    assert published == 0
    assert pub.kafka_connected is False

    # Retry exhaustion -> status == FAILED
    pub2 = KafkaOutboxPublisher(retry_limit=2, publish_timeout=0.05)
    mock_prod = AsyncMock()
    mock_prod.send_and_wait = AsyncMock(side_effect=asyncio.TimeoutError("broker timeout"))
    pub2._producer = mock_prod
    published2 = asyncio.run(pub2.publish_pending_batch(limit=10))
    assert published2 == 0
    assert pub2.failed_publish_count == 1
    row = db_session.query(OutboxEvent).filter_by(aggregate_id="txn_k_fail").one()
    assert row.status == "FAILED"
    assert row.retry_count == 2


def test_publisher_crash_recovery_preserves_event_id_and_graceful_shutdown(db_session):
    _, evt, _ = OutboxService(db_session).ingest_transaction(
        txn_id="txn_k_dup",
        provider_transaction_id="pay_k_dup",
        merchant_reference="ORD-K-DUP",
        amount=Decimal("11543.59"),
        currency="INR",
        payment_status="SUCCEEDED",
    )
    original_event_id = evt.id

    # Simulate crash after broker ack but before DB update (stale CLAIMED row)
    evt.status = "CLAIMED"
    evt.claimed_by = "crashed-publisher"
    evt.claimed_at = utc_now() - timedelta(seconds=120)
    db_session.commit()

    seen_envelopes = []

    async def fake_send(topic, value, key):
        seen_envelopes.append(json.loads(value.decode("utf-8")))

    pub = KafkaOutboxPublisher(retry_limit=2, publish_timeout=1.0, worker_id="pub-live")
    pub._producer = AsyncMock()
    pub._producer.send_and_wait = AsyncMock(side_effect=fake_send)
    pub._producer.stop = AsyncMock()

    count = asyncio.run(pub.publish_pending_batch(limit=10))
    assert count == 1
    assert seen_envelopes[0]["event_id"] == original_event_id

    db_session.expire_all()
    row = db_session.get(OutboxEvent, original_event_id)
    assert row.status == "PUBLISHED"

    # Graceful shutdown releases any remaining CLAIMED rows owned by this publisher
    evt2 = OutboxEvent(
        id="out_shut_1",
        event_type="TRANSACTION_INGESTED",
        aggregate_type="transaction",
        aggregate_id="txn_shut",
        dedup_key="txn_ingest:shut",
        payload_json=json.dumps({"transaction_id": "txn_shut"}),
        status="CLAIMED",
        claimed_by="pub-live",
        claimed_at=utc_now(),
        created_at=utc_now(),
    )
    db_session.add(evt2)
    db_session.commit()

    asyncio.run(pub.stop())
    db_session.expire_all()
    assert db_session.get(OutboxEvent, "out_shut_1").status == "PENDING"


def test_real_kafka_broker_topics_and_publish_roundtrip(db_session):
    if os.getenv("RECON_RUN_KAFKA_TESTS") != "1":
        pytest.skip("Real Kafka broker test requires RECON_RUN_KAFKA_TESTS=1")

    bootstrap = os.getenv("RECON_KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")

    async def run_broker_check():
        topics = await ensure_recon_topics(bootstrap, partitions=3, replication_factor=1)
        assert set(topics) == set(RECON_TOPICS)

        pub = KafkaOutboxPublisher(
            bootstrap_servers=bootstrap,
            client_id="recon-test-pub",
            publish_timeout=5.0,
            retry_limit=3,
            poll_interval_seconds=60.0,
        )
        await pub.start()
        try:
            consumer = AIOKafkaConsumer(
                "recon.transactions.events",
                bootstrap_servers=bootstrap,
                group_id="recon-test-verify-group",
                auto_offset_reset="earliest",
            )
            await consumer.start()
            try:
                _, evt, _ = OutboxService(db_session).ingest_transaction(
                    txn_id="txn_k_real_1",
                    provider_transaction_id="pay_k_real_1",
                    merchant_reference="ORD-K-REAL-1",
                    amount=Decimal("11543.59"),
                    currency="INR",
                    payment_status="SUCCEEDED",
                )
                count = await pub.publish_pending_batch(limit=10)
                assert count == 1
                assert pub.kafka_connected is True

                found = None
                for _ in range(20):
                    batch = await consumer.getmany(timeout_ms=500)
                    for _tp, msgs in batch.items():
                        for m in msgs:
                            data = json.loads(m.value.decode("utf-8"))
                            if data.get("event_id") == evt.id:
                                found = (m.key.decode("utf-8"), data)
                                break
                    if found:
                        break
                assert found is not None
                assert found[0] == "txn_k_real_1"
                assert found[1]["schema_version"] == "1.0"
            finally:
                await consumer.stop()
        finally:
            await pub.stop()

        db_session.expire_all()
        assert db_session.get(OutboxEvent, evt.id).status == "PUBLISHED"

    asyncio.run(run_broker_check())
