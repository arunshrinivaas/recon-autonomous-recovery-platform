import asyncio
import json
import os
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from aiokafka import AIOKafkaProducer, TopicPartition
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.consumer_idempotency import OperationalAnalytic
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.auren_client import (
    AurenClientError,
    AurenTimeoutError,
    AurenUnavailableError,
    auren_recovery_client,
)
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.kafka_consumer import (
    ReconKafkaConsumer,
    _handle_analytics,
    _handle_incident_investigation,
)
from backend.app.services.kafka_topics import ensure_recon_topics
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _auren_env(
    *,
    event_id: str | None = None,
    event_type: str,
    aggregate_id: str,
    mref: str,
    prov_txn_id: str | None = None,
    amount_paise: int | None = 499900,
    order_id: str | None = None,
    occurred_at: str | None = None,
    extra_payload: dict | None = None,
) -> dict:
    payload = {
        "source_system": "AUREN",
        "merchant_reference": mref,
        "currency": "INR",
    }
    if prov_txn_id:
        payload["provider_transaction_id"] = prov_txn_id
    if amount_paise is not None:
        payload["amount_paise"] = amount_paise
        payload["amount"] = f"{Decimal(amount_paise) / Decimal(100):.2f}"
    if order_id:
        payload["order_id"] = order_id
    if event_type == "payment.succeeded" and amount_paise is not None:
        payload["items"] = [
            {
                "variant_id": "var_1",
                "quantity": 1,
                "unit_price_paise": amount_paise,
                "line_total_paise": amount_paise,
                "currency": "INR",
            }
        ]
    if extra_payload:
        payload.update(extra_payload)

    return {
        "event_id": event_id or f"evt_aur_{uuid.uuid4().hex[:10]}",
        "event_type": event_type,
        "schema_version": "1.0",
        "event_version": "1.0",
        "producer": "AUREN",
        "aggregate_id": aggregate_id,
        "transaction_id": prov_txn_id,
        "merchant_reference": mref,
        "correlation_id": f"corr_{mref}",
        "occurred_at": occurred_at or utc_now().isoformat(),
        "currency": "INR",
        "amount_paise": amount_paise,
        "payload": payload,
    }


def test_auren_event_projection_lifecycle_and_analytics(db_session: Session):
    """Scenarios 1, 3, 4, 5, 6, 7 & PAYMENT.* analytics."""
    run_id = uuid.uuid4().hex[:6]

    # Scenario 1: payment.succeeded + order.created -> RECONCILED, 0 unresolved incidents
    mref_ok = f"AUR-OK-{run_id}"
    pay_ok = f"pay_ok_{run_id}"
    ord_ok = f"ord_ok_{run_id}"
    # Scenario 7: Out-of-order (order.created arrives before payment.succeeded)
    r_ord = project_auren_event(
        db_session,
        _auren_env(event_type="order.created", aggregate_id=ord_ok, mref=mref_ok, prov_txn_id=pay_ok, order_id=ord_ok),
    )
    assert r_ord["action"] == "ORDER_PROJECTED_AWAITING_PAYMENT"
    r_pay = project_auren_event(
        db_session,
        _auren_env(event_type="payment.succeeded", aggregate_id=pay_ok, mref=mref_ok, prov_txn_id=pay_ok),
    )
    assert r_pay["action"] == "RECONCILED"
    txn_ok = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay_ok))
    assert txn_ok is not None and txn_ok.data_origin == "AUREN" and txn_ok.currency == "INR"
    assert Decimal(txn_ok.amount) == Decimal("4999.00")

    # Scenario 6: Duplicate order.created -> 1 Order row only
    project_auren_event(
        db_session,
        _auren_env(event_type="order.created", aggregate_id=ord_ok, mref=mref_ok, prov_txn_id=pay_ok, order_id=ord_ok),
    )
    assert db_session.scalar(select(func.count()).select_from(Order).where(Order.merchant_reference == mref_ok)) == 1

    # Scenario 5: Duplicate payment event (same provider_transaction_id) -> no duplicate Transaction
    project_auren_event(
        db_session,
        _auren_env(event_type="payment.succeeded", aggregate_id=pay_ok, mref=mref_ok, prov_txn_id=pay_ok),
    )
    assert (
        db_session.scalar(
            select(func.count()).select_from(Transaction).where(Transaction.provider_transaction_id == pay_ok)
        )
        == 1
    )

    # Scenario 3: Failed payment -> FAILED_PAYMENT, NOTIFY_OR_CLOSE (no order reconstruction)
    mref_fail = f"AUR-FAIL-{run_id}"
    pay_fail = f"pay_fail_{run_id}"
    r_fail = project_auren_event(
        db_session,
        _auren_env(event_type="payment.failed", aggregate_id=pay_fail, mref=mref_fail, prov_txn_id=pay_fail),
    )
    assert r_fail["action"] == "INCIDENT_CREATED"
    inc_fail = db_session.get(Incident, r_fail["incidents"][0])
    assert inc_fail.incident_type in ("FAILED_PAYMENT", "UNKNOWN_STATE")
    rec_fail = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_fail.id))
    assert rec_fail is not None and rec_fail.operation_type == "NOTIFY_OR_CLOSE"

    # Scenario 4: Pending / grace period (payment.succeeded within grace_seconds=60 -> AWAITING_ORDER_GRACE)
    mref_grace = f"AUR-GRACE-{run_id}"
    pay_grace = f"pay_grace_{run_id}"
    r_grace = project_auren_event(
        db_session,
        _auren_env(event_type="payment.succeeded", aggregate_id=pay_grace, mref=mref_grace, prov_txn_id=pay_grace),
        grace_seconds=60,
    )
    assert r_grace["action"] == "AWAITING_ORDER_GRACE"
    assert db_session.scalar(select(Incident).where(Incident.transaction_id == f"auren_{pay_grace}")) is None

    # Analytics: PAYMENT.* increments transactions_events_total
    _handle_analytics(db_session, _auren_env(event_type="payment.succeeded", aggregate_id=pay_ok, mref=mref_ok, prov_txn_id=pay_ok))
    db_session.commit()
    cnt = db_session.scalar(
        select(OperationalAnalytic.metric_value).where(OperationalAnalytic.metric_key == "transactions_events_total")
    )
    assert cnt is not None and cnt >= 1


def test_auren_external_recovery_and_failure_modes(db_session: Session, monkeypatch):
    """Scenarios 2, 8, 9, 11, 12, 13, 14, 15."""
    run_id = uuid.uuid4().hex[:6]

    # Scenario 2: payment.succeeded with missing order -> RECONSTRUCT_ORDER targeting auren_commerce_api
    mref_miss = f"AUR-MISS-{run_id}"
    pay_miss = f"pay_miss_{run_id}"
    r_miss = project_auren_event(
        db_session,
        _auren_env(event_type="payment.succeeded", aggregate_id=pay_miss, mref=mref_miss, prov_txn_id=pay_miss),
        grace_seconds=0,
    )
    inc_miss = db_session.get(Incident, r_miss["incidents"][0])
    rec_miss = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_miss.id))
    assert rec_miss.target == "auren_commerce_api"
    assert rec_miss.operation_type == "RECONSTRUCT_ORDER"
    db_session.commit()

    executor = RecoveryExecutor(db_session)
    executor.approve(rec_miss, approver_identity="approver@recon.in")

    # Scenario 11: AUREN auth failure (401)
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: (_ for _ in ()).throw(AurenClientError(401, "Invalid X-Service-Token")),
    )
    with pytest.raises(RecoveryError) as exc11:
        executor.execute(rec_miss, actor="finops@recon.in")
    assert exc11.value.status_code == 401
    db_session.refresh(rec_miss)
    assert rec_miss.execution_status == "FAILED"

    # Scenario 13: AUREN unavailable (503)
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: (_ for _ in ()).throw(AurenUnavailableError("AUREN down")),
    )
    with pytest.raises(RecoveryError) as exc13:
        executor.execute(rec_miss, actor="finops@recon.in")
    assert exc13.value.status_code == 503

    # Scenario 14: Timeout after AUREN actually executed -> PENDING_CONFIRMATION -> verify() promotes to VERIFIED
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: (_ for _ in ()).throw(AurenTimeoutError("Read timeout")),
    )
    with pytest.raises(RecoveryError) as exc14:
        executor.execute(rec_miss, actor="finops@recon.in")
    assert exc14.value.status_code == 504
    db_session.refresh(rec_miss)
    assert rec_miss.execution_status == "PENDING_CONFIRMATION"
    assert rec_miss.verification_status == "AWAITING_EXTERNAL_CONFIRMATION"

    # Now independent verification queries AUREN and confirms the order was indeed reconstructed!
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda mref, **kw: {
            "order_exists": True,
            "order_id": "ord_auren_1",
            "merchant_reference": mref,
            "order_status": "CONFIRMED",
            "payment_status": "SIMULATED_PAID",
            "currency": "INR",
            "total_paise": 499900,
        },
    )
    verified = executor.verify(rec_miss, actor="verifier@recon.in")
    assert verified.execution_status == "COMPLETED"
    assert verified.verification_status == "VERIFIED"
    db_session.refresh(inc_miss)
    assert inc_miss.status == "RESOLVED"

    # Scenario 12: Duplicate recovery execution returns COMPLETED without calling AUREN again
    called = []
    monkeypatch.setattr(auren_recovery_client, "reconstruct_order", lambda *a, **kw: called.append(1))
    dup_res = executor.execute(rec_miss, actor="finops@recon.in")
    assert dup_res.execution_status == "COMPLETED"
    assert len(called) == 0

    # Scenario 8: inventory.reservation_failed -> RELEASE_INVENTORY -> AUREN API + verify
    mref_inv = f"AUR-INV-{run_id}"
    r_inv = project_auren_event(
        db_session,
        _auren_env(
            event_type="inventory.reservation_failed",
            aggregate_id="var_1",
            mref=mref_inv,
            extra_payload={"variant_id": "var_1", "requested_quantity": 2},
        ),
    )
    rec_inv = db_session.scalar(select(Recovery).where(Recovery.incident_id == r_inv["incident_id"]))
    assert rec_inv.operation_type == "RELEASE_INVENTORY"
    db_session.commit()
    executor.approve(rec_inv, approver_identity="approver@recon.in")
    monkeypatch.setattr(auren_recovery_client, "release_inventory", lambda *a, **kw: {"status": "RELEASED"})
    monkeypatch.setattr(auren_recovery_client, "verify_order", lambda mref, **kw: {"order_exists": False, "merchant_reference": mref})
    v_inv = executor.execute(rec_inv, actor="finops@recon.in")
    assert v_inv.verification_status == "VERIFIED"

    # Scenario 9: shipment.creation_failed -> RETRY_SHIPMENT -> AUREN API + verify
    mref_shp = f"AUR-SHP-{run_id}"
    r_shp = project_auren_event(
        db_session,
        _auren_env(event_type="shipment.creation_failed", aggregate_id=mref_shp, mref=mref_shp),
    )
    rec_shp = db_session.scalar(select(Recovery).where(Recovery.incident_id == r_shp["incident_id"]))
    assert rec_shp.operation_type == "RETRY_SHIPMENT"
    db_session.commit()
    executor.approve(rec_shp, approver_identity="approver@recon.in")
    monkeypatch.setattr(auren_recovery_client, "retry_shipment", lambda *a, **kw: {"status": "SHIPMENT_RETRIED"})
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda mref, **kw: {"order_exists": True, "order_status": "SHIPPED", "total_paise": 499900, "currency": "INR"},
    )
    v_shp = executor.execute(rec_shp, actor="finops@recon.in")
    assert v_shp.verification_status == "VERIFIED"


def test_real_kafka_auren_consumer_restart_and_redelivery(db_session: Session):
    """Scenario 10: Real Kafka broker delivery of AUREN event, consumer restart & redelivery idempotency."""
    if os.getenv("RECON_RUN_KAFKA_TESTS") != "1":
        pytest.skip("Real Kafka test requires RECON_RUN_KAFKA_TESTS=1")

    bootstrap = os.getenv("RECON_KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")
    run_id = uuid.uuid4().hex[:6]
    mref = f"AUR-KFK-{run_id}"
    pay_id = f"pay_kfk_{run_id}"
    env = _auren_env(event_type="payment.succeeded", aggregate_id=pay_id, mref=mref, prov_txn_id=pay_id)

    async def _run():
        await ensure_recon_topics(bootstrap, partitions=3, replication_factor=1)
        grp = f"recon-inc-aurm2-{run_id}"
        c1 = ReconKafkaConsumer(
            consumer_group=grp,
            topics=["recon.transactions.events"],
            handler=_handle_incident_investigation,
            bootstrap_servers=bootstrap,
        )
        await c1.start()
        prod = AIOKafkaProducer(bootstrap_servers=bootstrap, acks="all")
        await prod.start()
        try:
            await prod.send_and_wait(
                "recon.transactions.events",
                value=json.dumps(env).encode("utf-8"),
                key=mref.encode("utf-8"),
            )
            for _ in range(60):
                db_session.expire_all()
                has_inc = db_session.scalar(
                    select(Incident.id).where(Incident.transaction_id == f"auren_{pay_id}")
                )
                if c1.processed_count >= 1 and has_inc:
                    break
                await asyncio.sleep(0.25)
            assert c1.processed_count >= 1
        finally:
            await prod.stop()
            await c1.stop()

        # Simulate consumer restart + redelivery of the exact same event_id
        c2 = ReconKafkaConsumer(
            consumer_group=grp,
            topics=["recon.transactions.events"],
            handler=_handle_incident_investigation,
            bootstrap_servers=bootstrap,
        )
        c2._consumer = AsyncMock()
        tp = TopicPartition("recon.transactions.events", 0)
        from types import SimpleNamespace

        msg = SimpleNamespace(
            topic="recon.transactions.events",
            partition=0,
            offset=999,
            value=json.dumps(env).encode("utf-8"),
        )
        res = await c2.process_message(msg, tp)
        assert res == "DUPLICATE"

    asyncio.run(_run())
    assert db_session.scalar(
        select(func.count()).select_from(Incident).where(Incident.transaction_id == f"auren_{pay_id}")
    ) == 1
