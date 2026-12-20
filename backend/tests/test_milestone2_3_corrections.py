"""Milestone 2.3 Regression Tests: VERIFIED Protection, Blocked Invalid Recovery & Contradiction Investigation."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.services.auren_client import AurenUnavailableError, auren_recovery_client
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.incident_service import IncidentService
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _auren_env(
    *,
    event_id: str | None = None,
    event_type: str = "payment.succeeded",
    mref: str,
    prov_txn_id: str,
    amount_paise: int = 499900,
    items: list[dict] | None = None,
) -> dict:
    payload: dict = {
        "source_system": "AUREN",
        "merchant_reference": mref,
        "provider_transaction_id": prov_txn_id,
        "amount_paise": amount_paise,
        "currency": "INR",
    }
    if items is not None:
        payload["items"] = items
    return {
        "event_id": event_id or f"evt_m23_{uuid.uuid4().hex[:8]}",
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


def test_verified_recovery_is_terminal_and_cannot_regress(db_session: Session, monkeypatch):
    run_id = uuid.uuid4().hex[:6]
    mref = f"AUR-VER-{run_id}"
    pay_id = f"pay_ver_{run_id}"
    items = [{"variant_id": "var_1", "quantity": 1, "unit_price_paise": 499900, "line_total_paise": 499900, "currency": "INR"}]
    res = project_auren_event(db_session, _auren_env(mref=mref, prov_txn_id=pay_id, items=items), grace_seconds=0)
    inc = db_session.get(Incident, res["incidents"][0])
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id))
    db_session.commit()

    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: {"status": "RECONSTRUCTED", "order_id": f"ord_{run_id}", "total_paise": 499900},
    )
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda *a, **kw: {"order_exists": True, "currency": "INR", "total_paise": 499900, "order_status": "CONFIRMED"},
    )

    executor = RecoveryExecutor(db_session)
    executor.approve(rec, approver_identity="approver@recon.in")
    done = executor.execute(rec, actor="finops@recon.in")
    assert done.verification_status == "VERIFIED"
    assert done.execution_status == "COMPLETED"

    # Simulate AUREN becoming unavailable: re-verification must NOT regress VERIFIED
    def _boom(*a, **kw):
        raise AurenUnavailableError("AUREN down")

    monkeypatch.setattr(auren_recovery_client, "verify_order", _boom)
    again = executor.verify(rec.id, actor="finops@recon.in")
    assert again.verification_status == "VERIFIED"
    assert again.execution_status == "COMPLETED"

    # Re-approval is rejected (409) and execute() is idempotent
    with pytest.raises(RecoveryError) as exc:
        executor.approve(rec.id, approver_identity="approver@recon.in")
    assert exc.value.status_code == 409
    db_session.rollback()
    assert executor.execute(rec.id, actor="finops@recon.in").verification_status == "VERIFIED"
    db_session.commit()

    # Concurrent verification calls also preserve VERIFIED (if PostgreSQL or shared DB)
    if db_session.bind is not None and db_session.bind.dialect.name == "postgresql":
        worker_sl = sessionmaker(bind=db_session.bind, autoflush=False, autocommit=False)
        rec_id = rec.id

        def _worker():
            s = worker_sl()
            try:
                return RecoveryExecutor(s).verify(rec_id, actor="concurrent@recon.in").verification_status
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: _worker(), range(4), timeout=15))
        assert all(o == "VERIFIED" for o in outcomes)


def test_invalid_reconstruction_blocks_reexecution_while_transient_503_remains_retriable(
    db_session: Session, monkeypatch
):
    run_id = uuid.uuid4().hex[:6]
    # Case A: missing items -> AWAITING_MANUAL_INTERVENTION & BLOCKED, cannot re-execute
    res_bad = project_auren_event(
        db_session,
        _auren_env(mref=f"AUR-BLK-{run_id}", prov_txn_id=f"pay_blk_{run_id}", items=[]),
        grace_seconds=0,
    )
    inc_bad = db_session.get(Incident, res_bad["incidents"][0])
    rec_bad = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_bad.id))
    db_session.commit()

    ex = RecoveryExecutor(db_session)
    ex.approve(rec_bad, approver_identity="approver@recon.in")
    with pytest.raises(RecoveryError) as exc1:
        ex.execute(rec_bad, actor="finops@recon.in")
    assert exc1.value.status_code == 422
    db_session.refresh(rec_bad)
    assert rec_bad.execution_status == "AWAITING_MANUAL_INTERVENTION"
    assert rec_bad.verification_status == "BLOCKED"
    assert inc_bad.status in ("OPEN", "INVESTIGATING", "AWAITING_APPROVAL")

    # Repeated execution of the same blocked plan is rejected (409)
    with pytest.raises(RecoveryError) as exc2:
        ex.execute(rec_bad, actor="finops@recon.in")
    assert exc2.value.status_code == 409

    # Audit log recorded the block
    aud = db_session.scalars(select(AuditLog).where(AuditLog.incident_id == inc_bad.id)).all()
    assert any(a.action == "RECOVERY_BLOCKED_MANUAL_INTERVENTION" for a in aud)

    # Case B: transient 503 leaves execution_status=FAILED and allows retry when AUREN recovers
    items = [{"variant_id": "var_1", "quantity": 1, "unit_price_paise": 499900, "line_total_paise": 499900, "currency": "INR"}]
    res_ok = project_auren_event(
        db_session,
        _auren_env(mref=f"AUR-RET-{run_id}", prov_txn_id=f"pay_ret_{run_id}", items=items),
        grace_seconds=0,
    )
    inc_ok = db_session.get(Incident, res_ok["incidents"][0])
    rec_ok = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_ok.id))
    db_session.commit()

    ex.approve(rec_ok, approver_identity="approver@recon.in")
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: (_ for _ in ()).throw(AurenUnavailableError("AUREN 503")),
    )
    with pytest.raises(RecoveryError) as exc_503:
        ex.execute(rec_ok, actor="finops@recon.in")
    assert exc_503.value.status_code == 503
    db_session.refresh(rec_ok)
    assert rec_ok.execution_status == "FAILED"

    # Now AUREN recovers: retry succeeds
    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: {"status": "RECONSTRUCTED", "order_id": f"ord_ret_{run_id}", "total_paise": 499900},
    )
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda *a, **kw: {"order_exists": True, "currency": "INR", "total_paise": 499900, "order_status": "CONFIRMED"},
    )
    retried = ex.execute(rec_ok, actor="finops@recon.in")
    assert retried.execution_status == "COMPLETED"
    assert retried.verification_status == "VERIFIED"


def test_payment_contradiction_triggers_dedicated_investigation_and_blocks_auto_recovery(
    db_session: Session,
):
    run_id = uuid.uuid4().hex[:6]
    mref = f"AUR-CON-{run_id}"
    pay_id = f"pay_con_{run_id}"
    e1 = f"evt_succ_{run_id}"
    e2 = f"evt_fail_{run_id}"

    project_auren_event(
        db_session,
        _auren_env(event_id=e1, event_type="payment.succeeded", mref=mref, prov_txn_id=pay_id),
        grace_seconds=0,
    )
    res = project_auren_event(
        db_session,
        _auren_env(event_id=e2, event_type="payment.failed", mref=mref, prov_txn_id=pay_id),
        grace_seconds=0,
    )
    assert res["action"] == "CONTRADICTION_RECORDED"
    assert res["requires_reconciliation"] is True

    inc = db_session.get(Incident, res["incident_id"])
    assert inc is not None
    assert inc.incident_type == "PAYMENT_STATE_CONTRADICTION"
    assert inc.status == "INVESTIGATING"

    # Both event IDs & envelopes preserved, and RCA + agent trace generated
    ev = json.loads(inc.evidence_json)
    assert ev["requires_reconciliation"] is True
    assert {c["event_id"] for c in ev["contradictory_events"]} >= {e1, e2}

    rca = json.loads(inc.rca_json or "{}")
    assert "contradictory" in rca.get("primary_hypothesis", "").lower()
    assert len(rca.get("contradicting_evidence", [])) >= 2
    trace = json.loads(inc.agent_trace_json or "[]")
    assert any(t["agent"] == "kafka_investigator" for t in trace)

    # Zero automatic Recovery records created
    assert db_session.scalar(select(Recovery).where(Recovery.incident_id == inc.id)) is None

    # Manual re-investigation preserves contradictory_events and keeps status non-RESOLVED
    IncidentService(db_session).investigate_incident(inc)
    db_session.refresh(inc)
    ev_after = json.loads(inc.evidence_json)
    assert ev_after.get("requires_reconciliation") is True
    assert {c["event_id"] for c in ev_after.get("contradictory_events", [])} >= {e1, e2}
    assert inc.status == "INVESTIGATING"
