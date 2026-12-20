"""Deterministic tests for Milestone 4.13.3: Evidence Freshness & Two-Step Approval."""

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.auren_client import auren_recovery_client
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _envelope(
    *,
    event_type: str,
    mref: str,
    corr_id: str,
    pay_id: str,
    amount_paise: int = 450000,
    items: list[dict] | None = None,
) -> dict:
    payload: dict = {"payment_reference": pay_id, "merchant_reference": mref}
    if items is not None:
        payload["items"] = items
        payload["shipping_paise"] = 0
        payload["tax_paise"] = 0
    if event_type == "order.creation_failed":
        payload["failure_reason"] = "Demo fault: order persistence failed after payment succeeded."
    return {
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "event_version": "1.0",
        "event_type": event_type,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "producer": "auren-commerce",
        "merchant_reference": mref,
        "correlation_id": corr_id,
        "aggregate_type": "order" if "order" in event_type else "payment",
        "aggregate_id": pay_id,
        "payment_reference": pay_id,
        "amount_paise": amount_paise,
        "currency": "INR",
        "status": "SUCCEEDED" if event_type == "payment.succeeded" else "FAILED",
        "payload": payload,
    }


VALID_ITEMS = [
    {
        "variant_id": "var_silk_kurta",
        "quantity": 1,
        "unit_price_paise": 450000,
        "line_total_paise": 450000,
        "currency": "INR",
    }
]


def test_pending_payment_does_not_trigger_reconstruction(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-P-{uid}", f"corr-p-{uid}", f"pay_p_{uid}"
    res = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    assert res["action"] == "ORDER_CREATION_FAILED_PROJECTED"
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == res["incident_id"]))
    assert rec is not None
    assert rec.operation_type == "MONITOR_PENDING"
    assert rec.operation_type != "RECONSTRUCT_ORDER"


def test_pending_to_succeeded_updates_diagnosis_and_selects_reconstruct_order(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-U-{uid}", f"corr-u-{uid}", f"pay_u_{uid}"
    r1 = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    inc = db_session.get(Incident, r1["incident_id"])
    assert inc.incident_type == "ORDER_CREATION_FAILED"

    # Now payment.succeeded arrives
    project_auren_event(
        db_session,
        _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=60,
    )
    db_session.refresh(inc)
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))
    ev = json.loads(inc.evidence_json)
    assert inc.incident_type == "MISSING_ORDER"
    assert ev.get("diagnosis_stale") is False
    assert len(ev.get("prior_diagnoses", [])) >= 1
    assert rec.operation_type == "RECONSTRUCT_ORDER"
    assert rec.target == "auren_commerce_api"


def test_succeeded_plus_missing_order_selects_reconstruct_order(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-S-{uid}", f"corr-s-{uid}", f"pay_s_{uid}"
    project_auren_event(
        db_session,
        _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    r2 = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == r2["incident_id"]))
    assert rec.operation_type == "RECONSTRUCT_ORDER"
    assert rec.target == "auren_commerce_api"


def test_stale_diagnosis_cannot_be_approved(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-ST-{uid}", f"corr-st-{uid}", f"pay_st_{uid}"
    project_auren_event(
        db_session,
        _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    r2 = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    inc = db_session.get(Incident, r2["incident_id"])
    txn = db_session.get(Transaction, inc.transaction_id)
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))

    # Mutate underlying evidence after investigation
    txn.payment_status = "FAILED"
    db_session.commit()

    executor = RecoveryExecutor(db_session)
    pre = executor.evaluate_prechecks(rec)
    fresh_chk = next(c for c in pre["checks"] if c["check_id"] == "evidence_freshness")
    assert fresh_chk["status"] == "FAIL"
    assert pre["can_approve"] is False

    with pytest.raises(RecoveryError) as exc:
        executor.approve(rec, approver_identity="admin@recon.local")
    assert exc.value.status_code == 409


def test_evidence_change_after_approval_blocks_execution(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-EA-{uid}", f"corr-ea-{uid}", f"pay_ea_{uid}"
    project_auren_event(
        db_session,
        _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    r2 = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    inc = db_session.get(Incident, r2["incident_id"])
    txn = db_session.get(Transaction, inc.transaction_id)
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))

    executor = RecoveryExecutor(db_session)
    executor.approve(rec, approver_identity="admin@recon.local")
    assert rec.approval_status == "APPROVED"
    assert rec.execution_status == "NOT_STARTED"

    # Evidence changes after approval (e.g. amount changes)
    txn.amount = 9999
    db_session.commit()

    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec, actor="admin@recon.local")
    assert exc.value.status_code == 409


def test_duplicate_and_out_of_order_events_produce_consistent_plan(db_session):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-DUP-{uid}", f"corr-dup-{uid}", f"pay_dup_{uid}"
    env_fail = _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS)
    env_succ = _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS)

    project_auren_event(db_session, env_fail, grace_seconds=0)
    project_auren_event(db_session, env_succ, grace_seconds=60)
    # Duplicate payment.succeeded
    project_auren_event(db_session, env_succ, grace_seconds=60)

    txn = db_session.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
    incidents = db_session.scalars(select(Incident).where(Incident.transaction_id == txn.id)).all()
    assert len(incidents) == 1
    recs = db_session.scalars(select(Recovery).where(Recovery.incident_id == incidents[0].id)).all()
    assert len(recs) == 1
    assert recs[0].operation_type == "RECONSTRUCT_ORDER"
    assert recs[0].target == "auren_commerce_api"


def test_two_step_approval_execution_idempotency_and_mandatory_verification(db_session, monkeypatch):
    uid = uuid.uuid4().hex[:6]
    mref, corr, pay = f"AUR-2S-{uid}", f"corr-2s-{uid}", f"pay_2s_{uid}"
    project_auren_event(
        db_session,
        _envelope(event_type="payment.succeeded", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    r2 = project_auren_event(
        db_session,
        _envelope(event_type="order.creation_failed", mref=mref, corr_id=corr, pay_id=pay, items=VALID_ITEMS),
        grace_seconds=0,
    )
    inc = db_session.get(Incident, r2["incident_id"])
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))
    executor = RecoveryExecutor(db_session)

    # 8. Execution without approval is rejected
    with pytest.raises(RecoveryError) as unapproved_exc:
        executor.execute(rec, actor="admin@recon.local")
    assert unapproved_exc.value.status_code == 403

    # 7. Approval alone never executes recovery
    executor.approve(rec, approver_identity="admin@recon.local")
    assert rec.approval_status == "APPROVED"
    assert rec.execution_status == "NOT_STARTED"
    assert inc.status != "RESOLVED"

    # 9 & 11. Execution after valid approval + mandatory independent verification
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda body, **kw: {"status": "RECONSTRUCTED", "order_id": f"ord_{uid}"},
    )
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda mr, **kw: {"order_exists": True, "total_paise": 450000, "currency": "INR", "order_status": "PAID"},
    )
    executed = executor.execute(rec, actor="admin@recon.local")
    assert executed.execution_status == "COMPLETED"
    assert executed.verification_status == "VERIFIED"
    db_session.refresh(inc)
    assert inc.status == "RESOLVED"

    # 10. Duplicate execution remains idempotent
    dup = executor.execute(rec, actor="admin@recon.local")
    assert dup.verification_status == "VERIFIED"
    assert dup.execution_status == "COMPLETED"
