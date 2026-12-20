"""Regression tests for Milestone 4.14.4: AUREN order.created projection & consumer integrity."""

import asyncio
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiokafka import TopicPartition
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app import database
from backend.app.database import utc_now
from backend.app.models.auren_correlation import AurenCorrelationState
from backend.app.models.consumer_idempotency import ConsumerProcessedEvent
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.transaction import Transaction
from backend.app.services.auren_projector import (
    evaluate_expired_auren_correlations,
    project_auren_event,
)
from backend.app.services.kafka_consumer import ReconKafkaConsumer


def _auren_envelope(event_type: str, mref: str, *, event_id: str | None = None, order_id: str | None = None, occurred_at=None) -> dict:
    ts = (occurred_at or utc_now()).isoformat()
    return {
        "event_id": event_id or str(uuid.uuid4()),
        "event_version": "1.0",
        "schema_version": "1.0",
        "event_type": event_type,
        "occurred_at": ts,
        "producer": "AUREN",
        "aggregate_type": "order" if event_type.startswith("order.") else "payment",
        "aggregate_id": order_id or mref,
        "merchant_reference": mref,
        "correlation_id": f"corr-{mref}",
        "payment_reference": f"pay_{mref}",
        "order_id": order_id or f"ord_{mref}",
        "amount_paise": 450000,
        "currency": "INR",
        "status": "CONFIRMED" if event_type == "order.created" else "SUCCEEDED",
        "payload": {
            "source_system": "AUREN",
            "merchant_reference": mref,
            "payment_reference": f"pay_{mref}",
            "order_id": order_id or f"ord_{mref}",
            "order_status": "CONFIRMED",
        },
    }


def test_order_created_normal_and_duplicate_delivery(db_session):
    mref = f"AUR-NORM-{uuid.uuid4().hex[:6]}"
    pay_env = _auren_envelope("payment.succeeded", mref)
    ord_env = _auren_envelope("order.created", mref, order_id="ord_1001")

    r1 = project_auren_event(db_session, pay_env, grace_seconds=15)
    assert r1["action"] == "AWAITING_ORDER_GRACE"

    r2 = project_auren_event(db_session, ord_env, topic="recon.orders.events")
    assert r2["action"] in ("ORDER_PROJECTED_RECONCILED", "RECONCILED", "ORDER_PROJECTED")
    db_session.commit()

    ord_row = db_session.scalar(select(Order).where(Order.merchant_reference == mref))
    assert ord_row is not None
    assert ord_row.order_status == "CONFIRMED"

    corr = db_session.scalar(select(AurenCorrelationState).where(AurenCorrelationState.merchant_reference == mref))
    assert corr is not None
    assert corr.order_state == "CREATED"
    assert corr.resolution_state == "RECONCILED"

    # Duplicate delivery of the exact same order.created event_id is idempotently ignored
    dup = project_auren_event(db_session, ord_env, topic="recon.orders.events")
    assert dup["action"] == "DUPLICATE_EVENT_IGNORED"


def test_delayed_order_created_resolves_correlation_and_missing_order_still_fires_when_absent(db_session):
    # 1. Delayed order.created arrives after payment.succeeded and resolves
    mref_delayed = f"AUR-DELAY-{uuid.uuid4().hex[:6]}"
    t0 = utc_now() - timedelta(seconds=10)
    project_auren_event(db_session, _auren_envelope("payment.succeeded", mref_delayed, occurred_at=t0), grace_seconds=15)
    db_session.commit()

    project_auren_event(db_session, _auren_envelope("order.created", mref_delayed), topic="recon.orders.events", grace_seconds=15)
    db_session.commit()

    corr_delayed = db_session.scalar(select(AurenCorrelationState).where(AurenCorrelationState.merchant_reference == mref_delayed))
    assert corr_delayed.resolution_state == "RECONCILED"
    assert db_session.scalar(select(Incident).join(Transaction).where(Transaction.merchant_reference == mref_delayed)) is None

    # 2. Genuinely missing order still raises MISSING_ORDER once deadline expires
    mref_missing = f"AUR-MISS-{uuid.uuid4().hex[:6]}"
    project_auren_event(db_session, _auren_envelope("payment.succeeded", mref_missing), grace_seconds=15)
    db_session.commit()

    corr_miss = db_session.scalar(select(AurenCorrelationState).where(AurenCorrelationState.merchant_reference == mref_missing))
    corr_miss.deadline_at = utc_now() - timedelta(seconds=1)
    db_session.commit()

    raised = evaluate_expired_auren_correlations(db_session, consumer_lag=0)
    assert raised == 1
    inc = db_session.scalar(select(Incident).join(Transaction).where(Transaction.merchant_reference == mref_missing))
    assert inc is not None
    assert inc.incident_type == "MISSING_ORDER"


def test_consumer_retries_handler_integrity_error_and_commits_offset_only_after_success(db_session, monkeypatch):
    """Handler IntegrityError must NOT be swallowed as DUPLICATE; consumer must retry and commit offset only after success."""
    monkeypatch.setattr(database, "SessionLocal", lambda: db_session)
    # Prevent _execute_db_tx's `with database.SessionLocal() as db:` from closing the test fixture session
    monkeypatch.setattr(db_session, "close", lambda: None)

    mref = f"AUR-RETRY-{uuid.uuid4().hex[:6]}"
    env = _auren_envelope("order.created", mref)
    attempts = {"count": 0}

    def flaky_handler(db, envelope):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise IntegrityError("INSERT INTO auren_correlation_states ...", {}, Exception("duplicate key"))
        project_auren_event(db, envelope, topic="recon.orders.events")

    consumer = ReconKafkaConsumer(
        consumer_group="recon-incident-investigation",
        topics=["recon.orders.events"],
        handler=flaky_handler,
        retry_limit=3,
    )
    fake_kafka = SimpleNamespace(commit=AsyncMock())
    consumer._consumer = fake_kafka
    consumer._send_to_dlq = AsyncMock()

    tp = TopicPartition("recon.orders.events", 1)
    msg = SimpleNamespace(
        topic="recon.orders.events",
        partition=1,
        offset=775,
        value=json.dumps(env).encode("utf-8"),
    )

    result = asyncio.run(consumer.process_message(msg, tp))
    assert result == "COMPLETED"
    assert attempts["count"] == 2
    assert consumer.retry_count == 1
    assert consumer.duplicate_count == 0
    fake_kafka.commit.assert_awaited_once_with({tp: 776})
    consumer._send_to_dlq.assert_not_awaited()

    # Order is persisted and ConsumerProcessedEvent is COMPLETED
    assert db_session.scalar(select(Order).where(Order.merchant_reference == mref)) is not None
    cpe = db_session.scalar(
        select(ConsumerProcessedEvent).where(
            ConsumerProcessedEvent.consumer_group == "recon-incident-investigation",
            ConsumerProcessedEvent.event_id == env["event_id"],
        )
    )
    assert cpe is not None and cpe.processing_status == "COMPLETED"

    # Restart / replay of the same message is now cleanly deduplicated without re-running handler
    result_replay = asyncio.run(consumer.process_message(msg, tp))
    assert result_replay == "DUPLICATE"
    assert attempts["count"] == 2
