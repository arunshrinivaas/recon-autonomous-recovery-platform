"""Milestone 2.2 Regression Tests: REC-CTX-01 & PROJ-STATE-01."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.auren_client import auren_recovery_client
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _env(
    *,
    event_id: str | None = None,
    event_type: str = "payment.succeeded",
    mref: str,
    prov_txn_id: str,
    amount_paise: int = 499900,
    items=...,
    shipping_paise: int | None = None,
) -> dict:
    payload: dict = {
        "source_system": "AUREN",
        "merchant_reference": mref,
        "provider_transaction_id": prov_txn_id,
        "amount_paise": amount_paise,
        "amount": f"{Decimal(amount_paise) / Decimal(100):.2f}",
        "currency": "INR",
    }
    if shipping_paise is not None:
        payload["shipping_paise"] = shipping_paise
    if items is not ...:
        payload["items"] = items

    return {
        "event_id": event_id or f"evt_m22_{uuid.uuid4().hex[:8]}",
        "event_type": event_type,
        "schema_version": "1.0",
        "event_version": "1.0",
        "producer": "AUREN",
        "aggregate_id": prov_txn_id,
        "transaction_id": prov_txn_id,
        "merchant_reference": mref,
        "correlation_id": f"corr_{mref}",
        "occurred_at": utc_now().isoformat(),
        "currency": "INR",
        "amount_paise": amount_paise,
        "payload": payload,
    }


@pytest.mark.parametrize(
    "bad_items",
    [
        ...,  # missing items
        [],  # empty items
        [{"variant_id": "", "quantity": 1, "unit_price_paise": 499900, "line_total_paise": 499900}],  # missing variant_id
        [{"variant_id": "var_x", "quantity": 0, "unit_price_paise": 499900, "line_total_paise": 0}],  # zero qty
        [{"variant_id": "var_x", "quantity": -1, "unit_price_paise": 499900, "line_total_paise": -499900}],  # negative qty
        [{"variant_id": "var_x", "quantity": 1}],  # missing unit_price_paise
        [{"variant_id": "var_x", "quantity": 1, "unit_price_paise": 499900, "line_total_paise": 499900, "currency": "USD"}],  # currency mismatch
        [{"variant_id": "var_x", "quantity": 1, "unit_price_paise": 100000, "line_total_paise": 100000, "currency": "INR"}],  # amount mismatch vs 499900
    ],
)
def test_reconstruction_rejects_invalid_or_missing_context_without_var1_fallback(
    db_session: Session, monkeypatch, bad_items
):
    run_id = uuid.uuid4().hex[:6]
    mref = f"AUR-BADCTX-{run_id}"
    pay_id = f"pay_badctx_{run_id}"
    res = project_auren_event(
        db_session,
        _env(mref=mref, prov_txn_id=pay_id, items=bad_items),
        grace_seconds=0,
    )
    inc = db_session.get(Incident, res["incidents"][0])
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))
    db_session.commit()

    called = []
    monkeypatch.setattr(auren_recovery_client, "reconstruct_order", lambda *a, **kw: called.append(1))

    executor = RecoveryExecutor(db_session)
    executor.approve(rec, approver_identity="approver@recon.in")
    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec, actor="finops@recon.in")
    assert exc.value.status_code == 422
    assert len(called) == 0  # Never called AUREN with fabricated var_1
    db_session.refresh(rec)
    db_session.refresh(inc)
    assert rec.execution_status == "AWAITING_MANUAL_INTERVENTION"
    assert rec.verification_status == "BLOCKED"
    assert inc.status in ("OPEN", "INVESTIGATING", "AWAITING_APPROVAL")


def test_reconstruction_accepts_valid_context_with_shipping(db_session: Session, monkeypatch):
    run_id = uuid.uuid4().hex[:6]
    mref = f"AUR-GOODCTX-{run_id}"
    pay_id = f"pay_goodctx_{run_id}"
    items = [
        {"variant_id": "var_real_99", "quantity": 2, "unit_price_paise": 200000, "line_total_paise": 400000, "currency": "INR"}
    ]
    res = project_auren_event(
        db_session,
        _env(mref=mref, prov_txn_id=pay_id, amount_paise=425000, shipping_paise=25000, items=items),
        grace_seconds=0,
    )
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == res["incidents"][0]))
    db_session.commit()

    captured = {}

    def fake_reconstruct(payload, **kw):
        captured.update(payload)
        return {"status": "RECONSTRUCTED", "order_id": "ord_99"}

    monkeypatch.setattr(auren_recovery_client, "reconstruct_order", fake_reconstruct)
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda m, **kw: {"order_exists": True, "order_status": "CONFIRMED", "currency": "INR", "total_paise": 425000},
    )
    executor = RecoveryExecutor(db_session)
    executor.approve(rec, approver_identity="approver@recon.in")
    verified = executor.execute(rec, actor="finops@recon.in")
    assert verified.verification_status == "VERIFIED"
    assert captured["items"][0]["variant_id"] == "var_real_99"
    assert captured["items"][0]["quantity"] == 2


def test_payment_state_monotonicity_and_contradiction_handling(db_session: Session):
    run_id = uuid.uuid4().hex[:6]

    # 1. SUCCEEDED -> duplicate SUCCEEDED (idempotent)
    mref1 = f"AUR-MONO1-{run_id}"
    pay1 = f"pay_mono1_{run_id}"
    project_auren_event(db_session, _env(event_id="e1", event_type="payment.succeeded", mref=mref1, prov_txn_id=pay1), grace_seconds=0)
    r_dup = project_auren_event(db_session, _env(event_id="e2", event_type="payment.succeeded", mref=mref1, prov_txn_id=pay1), grace_seconds=0)
    assert r_dup["action"] == "IDEMPOTENT_PAYMENT_STATE"

    # 2. SUCCEEDED -> late FAILED: preserves SUCCEEDED, records both events, no auto-recovery
    r_late_fail = project_auren_event(
        db_session,
        _env(event_id="e3", event_type="payment.failed", mref=mref1, prov_txn_id=pay1),
        grace_seconds=0,
    )
    assert r_late_fail["action"] == "CONTRADICTION_RECORDED"
    assert r_late_fail["requires_reconciliation"] is True
    txn1 = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay1))
    assert txn1.payment_status == "SUCCEEDED"
    inc1 = db_session.get(Incident, r_late_fail["incident_id"])
    ev1 = json.loads(inc1.evidence_json)
    assert ev1["requires_reconciliation"] is True
    assert len(ev1["contradictory_events"]) >= 2

    # 3. FAILED -> duplicate FAILED (idempotent), then FAILED -> late SUCCEEDED (contradiction, no auto-recovery)
    mref2 = f"AUR-MONO2-{run_id}"
    pay2 = f"pay_mono2_{run_id}"
    r_f1 = project_auren_event(db_session, _env(event_id="f1", event_type="payment.failed", mref=mref2, prov_txn_id=pay2), grace_seconds=0)
    r_f2 = project_auren_event(db_session, _env(event_id="f2", event_type="payment.failed", mref=mref2, prov_txn_id=pay2), grace_seconds=0)
    assert r_f2["action"] == "IDEMPOTENT_PAYMENT_STATE"

    r_late_succ = project_auren_event(
        db_session,
        _env(event_id="f3", event_type="payment.succeeded", mref=mref2, prov_txn_id=pay2),
        grace_seconds=0,
    )
    assert r_late_succ["action"] == "CONTRADICTION_RECORDED"
    txn2 = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay2))
    assert txn2.payment_status == "FAILED"
    # Confirm no RECONSTRUCT_ORDER recovery was created from contradictory success
    recs2 = db_session.scalars(select(Recovery).where(Recovery.incident_id == r_f1["incidents"][0])).all()
    assert all(r.operation_type != "RECONSTRUCT_ORDER" for r in recs2)

    # 4. PENDING -> SUCCEEDED (accepted)
    mref3 = f"AUR-MONO3-{run_id}"
    pay3 = f"pay_mono3_{run_id}"
    project_auren_event(
        db_session,
        {"event_id": "o1", "event_type": "order.created", "schema_version": "1.0", "producer": "AUREN",
         "aggregate_id": "ord_3", "transaction_id": pay3, "merchant_reference": mref3, "correlation_id": mref3,
         "occurred_at": utc_now().isoformat(), "currency": "INR", "amount_paise": 499900,
         "payload": {"source_system": "AUREN", "order_id": "ord_3", "amount_paise": 499900}},
    )
    r_p2s = project_auren_event(db_session, _env(event_id="p1", event_type="payment.succeeded", mref=mref3, prov_txn_id=pay3), grace_seconds=0)
    assert r_p2s["action"] == "RECONCILED"
    txn3 = db_session.scalar(select(Transaction).where(Transaction.provider_transaction_id == pay3))
    assert txn3.payment_status == "SUCCEEDED"
