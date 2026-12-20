import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.auren_projector import (
    project_auren_event,
    validate_auren_envelope,
)
from backend.app.services.kafka_consumer import (
    EnvelopeValidationError,
    validate_event_envelope,
)


def _canonical_env(
    *,
    event_id: str | None = None,
    event_type: str,
    aggregate_id: str,
    mref: str,
    payment_ref: str | None = None,
    order_id: str | None = None,
    amount_paise: int | None = 299900,
    status: str = "PENDING",
    event_version: str = "1.0",
    currency: str = "INR",
    failure_code: str | None = None,
    failure_reason: str | None = None,
    extra_payload: dict | None = None,
) -> dict:
    payload = {
        "merchant_reference": mref,
        "currency": currency,
        "status": status,
    }
    if payment_ref:
        payload["provider_transaction_id"] = payment_ref
        payload["payment_reference"] = payment_ref
    if order_id:
        payload["order_id"] = order_id
    if amount_paise is not None:
        payload["amount_paise"] = amount_paise
    if failure_code:
        payload["failure_code"] = failure_code
    if failure_reason:
        payload["failure_reason"] = failure_reason
    if extra_payload:
        payload.update(extra_payload)

    return {
        "event_id": event_id or f"evt_481_{uuid.uuid4().hex[:10]}",
        "event_version": event_version,
        "schema_version": event_version,
        "event_type": event_type,
        "occurred_at": utc_now().isoformat(),
        "producer": "AUREN",
        "aggregate_id": aggregate_id,
        "merchant_reference": mref,
        "correlation_id": f"corr_{mref}",
        "order_id": order_id,
        "payment_reference": payment_ref,
        "transaction_id": payment_ref,
        "amount_paise": amount_paise,
        "currency": currency,
        "status": status,
        "failure_code": failure_code,
        "failure_reason": failure_reason,
        "metadata": {},
        "payload": payload,
    }


def test_unknown_event_version_and_invalid_currency_rejected():
    """Unknown event versions and non-INR currencies fail safely without silent projection."""
    bad_ver = _canonical_env(
        event_type="payment.initiated",
        aggregate_id="pay_badver",
        mref="AUR-481-VER",
        payment_ref="pay_badver",
        event_version="2.0",
    )
    with pytest.raises(ValueError, match="Unsupported AUREN event version"):
        validate_auren_envelope(bad_ver)

    with pytest.raises(EnvelopeValidationError, match="Unsupported schema_version"):
        validate_event_envelope(json.dumps(bad_ver).encode("utf-8"))

    bad_curr = _canonical_env(
        event_type="payment.initiated",
        aggregate_id="pay_badcurr",
        mref="AUR-481-CURR",
        payment_ref="pay_badcurr",
        currency="USD",
    )
    with pytest.raises(ValueError, match="Unsupported AUREN currency"):
        validate_auren_envelope(bad_curr)


def test_payment_initiated_and_pending_never_treated_as_failed(db_session: Session):
    """payment.initiated and payment.pending stay PENDING and never trigger failure/refund."""
    run = uuid.uuid4().hex[:6]
    mref = f"AUR-PEND-{run}"
    pay_ref = f"pay_pend_{run}"

    r1 = project_auren_event(
        db_session,
        _canonical_env(
            event_type="payment.initiated",
            aggregate_id=pay_ref,
            mref=mref,
            payment_ref=pay_ref,
            status="INITIATED",
        ),
    )
    assert r1["action"] == "PAYMENT_PENDING_PROJECTED"

    r2 = project_auren_event(
        db_session,
        _canonical_env(
            event_type="payment.pending",
            aggregate_id=pay_ref,
            mref=mref,
            payment_ref=pay_ref,
            status="PENDING",
        ),
    )
    assert r2["action"] == "IDEMPOTENT_PAYMENT_STATE"

    txn = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay_ref))
    assert txn is not None
    assert txn.payment_status == "PENDING"
    assert txn.currency == "INR"
    incidents = db_session.scalars(select(Incident).where(Incident.transaction_id == txn.id)).all()
    assert incidents == []


def test_order_creation_failed_inventory_lifecycle_and_out_of_order(db_session: Session):
    """Cover order.creation_failed, inventory.reserved/released, out-of-order, dedup, and contradiction."""
    run = uuid.uuid4().hex[:6]

    # 1. payment.succeeded + order.creation_failed -> MISSING_ORDER + RECONSTRUCT_ORDER (no auto-refund)
    mref_ocf = f"AUR-OCF-{run}"
    pay_ocf = f"pay_ocf_{run}"
    project_auren_event(
        db_session,
        _canonical_env(
            event_type="payment.succeeded",
            aggregate_id=pay_ocf,
            mref=mref_ocf,
            payment_ref=pay_ocf,
            status="SUCCEEDED",
        ),
        grace_seconds=0,
    )
    r_ocf = project_auren_event(
        db_session,
        _canonical_env(
            event_type="order.creation_failed",
            aggregate_id=mref_ocf,
            mref=mref_ocf,
            payment_ref=pay_ocf,
            status="FAILED",
            failure_code="ORDER_PERSISTENCE_FAILED",
            failure_reason="Order DB insert failed",
        ),
        topic="recon.orders.events",
    )
    assert r_ocf["action"] == "ORDER_CREATION_FAILED_PROJECTED"
    inc = db_session.get(Incident, r_ocf["incident_id"])
    assert inc is not None
    assert inc.incident_type == "MISSING_ORDER"
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))
    assert rec is not None
    assert rec.operation_type == "RECONSTRUCT_ORDER"
    assert rec.approval_status == "PENDING"

    # 2. Out-of-order: payment.initiated arriving AFTER payment.succeeded must NOT regress SUCCEEDED -> PENDING
    r_stale = project_auren_event(
        db_session,
        _canonical_env(
            event_type="payment.initiated",
            aggregate_id=pay_ocf,
            mref=mref_ocf,
            payment_ref=pay_ocf,
            status="INITIATED",
        ),
    )
    assert r_stale["action"] == "STALE_PENDING_IGNORED"
    txn_ocf = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay_ocf))
    assert txn_ocf.payment_status == "SUCCEEDED"

    # 3. Duplicate event_id deduplication
    dup_id = f"evt_dup_{run}"
    dup_env = _canonical_env(
        event_id=dup_id,
        event_type="inventory.reserved",
        aggregate_id=f"ord_res_{run}",
        mref=f"AUR-RES-{run}",
        status="RESERVED",
    )
    assert project_auren_event(db_session, dup_env, topic="recon.orders.events")["action"] == "INVENTORY_RESERVED_PROJECTED"
    assert project_auren_event(db_session, dup_env, topic="recon.orders.events")["action"] == "DUPLICATE_EVENT_IGNORED"

    # 4. inventory.reservation_failed -> INVENTORY_CONFLICT, then inventory.released -> RESOLVED
    mref_inv = f"AUR-INV-{run}"
    r_inv_fail = project_auren_event(
        db_session,
        _canonical_env(
            event_type="inventory.reservation_failed",
            aggregate_id=f"var_{run}",
            mref=mref_inv,
            status="FAILED",
        ),
        topic="recon.orders.events",
    )
    assert r_inv_fail["action"] == "INVENTORY_CONFLICT_CREATED"
    r_inv_rel = project_auren_event(
        db_session,
        _canonical_env(
            event_type="inventory.released",
            aggregate_id=f"var_{run}",
            mref=mref_inv,
            status="RELEASED",
        ),
        topic="recon.orders.events",
    )
    assert r_inv_rel["action"] == "INVENTORY_RELEASED_PROJECTED"
    inv_inc = db_session.get(Incident, r_inv_fail["incident_id"])
    assert inv_inc.status == "RESOLVED"

    # 5. Contradictory payment event: SUCCEEDED then FAILED -> PAYMENT_STATE_CONTRADICTION
    r_con = project_auren_event(
        db_session,
        _canonical_env(
            event_type="payment.failed",
            aggregate_id=pay_ocf,
            mref=mref_ocf,
            payment_ref=pay_ocf,
            status="FAILED",
            failure_code="PAYMENT_FAILED",
        ),
    )
    assert r_con["action"] == "CONTRADICTION_RECORDED"
    assert r_con["requires_reconciliation"] is True
    assert db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay_ocf)).payment_status == "SUCCEEDED"

    # 6. order.cancelled updates Order status
    mref_can = f"AUR-CAN-{run}"
    ord_can = f"ord_can_{run}"
    project_auren_event(
        db_session,
        _canonical_env(
            event_type="order.created",
            aggregate_id=ord_can,
            mref=mref_can,
            order_id=ord_can,
            status="CONFIRMED",
        ),
        topic="recon.orders.events",
    )
    r_can = project_auren_event(
        db_session,
        _canonical_env(
            event_type="order.cancelled",
            aggregate_id=ord_can,
            mref=mref_can,
            order_id=ord_can,
            status="CANCELLED",
        ),
        topic="recon.orders.events",
    )
    assert r_can["action"] == "ORDER_CANCELLED_PROJECTED"
    ord_row = db_session.get(Order, f"auren_ord_{ord_can}")
    assert ord_row is not None
    assert ord_row.order_status == "CANCELLED"
