"""Targeted tests for Milestone 4.13.5: Canonical Fingerprint, Locking, Binding, and Refund RBAC."""

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from backend.app.database import utc_now
from backend.app.models.auth import Operator
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.auth_service import AuthService
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.evidence_freshness import (
    compute_evidence_version,
    refresh_unresolved_incidents_on_evidence_change,
)
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _seed_case(
    db,
    *,
    items: list[dict] | None = None,
    op_type: str = "RECONSTRUCT_ORDER",
    target: str = "auren_commerce_api",
    inc_type: str = "MISSING_ORDER",
    payment_status: str = "SUCCEEDED",
) -> tuple[Transaction, Incident, Recovery]:
    uid = uuid.uuid4().hex[:8]
    txn = Transaction(
        id=f"txn_4135_{uid}",
        provider_transaction_id=f"pay_4135_{uid}",
        merchant_reference=f"AUR-4135-{uid}",
        idempotency_key=f"idem_4135_{uid}",
        amount=Decimal("4500.00"),
        currency="INR",
        payment_status=payment_status,
        data_origin="AUREN",
        correlation_id=f"corr_4135_{uid}",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(txn)
    db.flush()

    ev = {
        "source_system": "AUREN",
        "auren_envelope": {
            "event_version": "1.0",
            "amount_paise": 450000,
            "currency": "INR",
            "payload": {"items": items or [{"variant_id": "var_a", "quantity": 1, "unit_price_paise": 450000, "line_total_paise": 450000, "currency": "INR"}]},
        },
    }
    inc = Incident(
        id=f"inc_4135_{uid}",
        transaction_id=txn.id,
        incident_type=inc_type,
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Test 4.13.5",
        evidence_json=json.dumps(ev),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(inc)
    db.flush()

    rec = Recovery(
        id=f"rec_4135_{uid}",
        incident_id=inc.id,
        idempotency_key=f"idem_rec_4135_{uid}",
        proposed_action=f"Execute {op_type}",
        operation_type=op_type,
        target=target,
        reason="Test reason",
        expected_result="Verified",
        risk="MEDIUM",
        compensation_strategy="Rollback",
        required_permission="recovery:approve" if "REFUND" in op_type else "recovery:execute",
        approval_status="PENDING",
        execution_status="NOT_STARTED",
        verification_status="PENDING",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(rec)
    db.flush()

    ev["evidence_version"] = compute_evidence_version(db, txn, inc, recovery=rec)
    ev["diagnosis_stale"] = False
    inc.evidence_json = json.dumps(ev)
    db.commit()
    return txn, inc, rec


def test_different_auren_items_and_quantity_changes_invalidate_freshness(db_session):
    txn, inc, rec = _seed_case(
        db_session,
        items=[{"variant_id": "var_a", "quantity": 1, "unit_price_paise": 450000, "line_total_paise": 450000, "currency": "INR"}],
    )
    v1 = compute_evidence_version(db_session, txn, inc, recovery=rec)

    # 1. Different variant_id -> different fingerprint
    ev = json.loads(inc.evidence_json)
    ev["auren_envelope"]["payload"]["items"][0]["variant_id"] = "var_b"
    inc.evidence_json = json.dumps(ev)
    v2 = compute_evidence_version(db_session, txn, inc, recovery=rec)
    assert v2 != v1

    # 2. Quantity change -> different fingerprint
    ev["auren_envelope"]["payload"]["items"][0]["quantity"] = 2
    inc.evidence_json = json.dumps(ev)
    v3 = compute_evidence_version(db_session, txn, inc, recovery=rec)
    assert v3 != v2


def test_operation_type_and_target_changes_invalidate_approval(db_session):
    txn, inc, rec = _seed_case(db_session)
    executor = RecoveryExecutor(db_session)
    executor.approve(rec, approver_identity="admin@recon.local")

    # 3 & 4. Mutate operation_type or target after approval -> blocked at execute
    rec.operation_type = "RECONCILE_RECORD"
    db_session.commit()
    with pytest.raises(RecoveryError) as exc1:
        executor.execute(rec, actor="admin@recon.local")
    assert exc1.value.status_code == 409

    rec.operation_type = "RECONSTRUCT_ORDER"
    rec.target = "orders_db"
    db_session.commit()
    with pytest.raises(RecoveryError) as exc2:
        executor.execute(rec, actor="admin@recon.local")
    assert exc2.value.status_code == 409


def test_irrelevant_volatile_fields_do_not_invalidate_freshness(db_session):
    txn, inc, rec = _seed_case(db_session)
    v1 = compute_evidence_version(db_session, txn, inc, recovery=rec)

    ev = json.loads(inc.evidence_json)
    ev["auren_envelope"]["occurred_at"] = "2026-12-20T12:00:00Z"
    ev["auren_envelope"]["payload"]["customer_email"] = "volatile@example.com"
    inc.evidence_json = json.dumps(ev)
    txn.updated_at = datetime.now(timezone.utc)
    v2 = compute_evidence_version(db_session, txn, inc, recovery=rec)
    assert v2 == v1


def test_failed_refresh_rolls_back_cleanly(db_session, monkeypatch):
    txn, inc, rec = _seed_case(db_session, inc_type="ORDER_CREATION_FAILED", payment_status="PENDING")
    txn.payment_status = "SUCCEEDED"
    db_session.commit()

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated refresh failure inside savepoint")

    monkeypatch.setattr(
        "backend.app.services.evidence_freshness.is_diagnosis_stale",
        _boom,
    )

    with pytest.raises(RuntimeError, match="Simulated refresh failure inside savepoint"):
        refresh_unresolved_incidents_on_evidence_change(db_session, txn)
    db_session.rollback()
    db_session.refresh(inc)
    # Savepoint rolled back any partial mutation
    assert inc.incident_type == "ORDER_CREATION_FAILED"


def test_refund_rbac_metadata_and_endpoint_enforcement(client, db_session):
    auth_svc = AuthService(db_session)
    _, _, rec = _seed_case(
        db_session,
        op_type="RETRY_REFUND",
        target="payment_gateway",
        inc_type="DUPLICATE_REFERENCE",
    )
    assert rec.required_permission == "recovery:approve"

    users = [
        ("viewer_4135@recon.in", "VIEWER"),
        ("finops_4135@recon.in", "FINANCIAL_OPERATIONS"),
        ("approver_4135@recon.in", "RECOVERY_APPROVER"),
        ("admin_4135@recon.in", "ADMINISTRATOR"),
    ]
    for email, role in users:
        if not db_session.scalar(select(Operator).where(Operator.email == email)):
            auth_svc.create_operator(email=email, name=role, password="TestPassword123!", role=role)

    def _login(email: str):
        client.cookies.clear()
        r = client.post("/api/auth/login", json={"email": email, "password": "TestPassword123!"})
        assert r.status_code == 200
        return r.cookies.get("recon_csrf")

    # VIEWER cannot approve or execute
    csrf_v = _login("viewer_4135@recon.in")
    assert client.post(f"/api/recoveries/{rec.id}/approve", headers={"X-CSRF-Token": csrf_v}).status_code == 403
    assert client.post(f"/api/recoveries/{rec.id}/execute", headers={"X-CSRF-Token": csrf_v}).status_code == 403

    # FINANCIAL_OPERATIONS cannot approve, and cannot execute without approval (403)
    csrf_f = _login("finops_4135@recon.in")
    assert client.post(f"/api/recoveries/{rec.id}/approve", headers={"X-CSRF-Token": csrf_f}).status_code == 403
    assert client.post(f"/api/recoveries/{rec.id}/execute", headers={"X-CSRF-Token": csrf_f}).status_code == 403

    # RECOVERY_APPROVER can approve, cannot execute
    csrf_a = _login("approver_4135@recon.in")
    assert client.post(f"/api/recoveries/{rec.id}/approve", headers={"X-CSRF-Token": csrf_a}).status_code == 200
    assert client.post(f"/api/recoveries/{rec.id}/execute", headers={"X-CSRF-Token": csrf_a}).status_code == 403

    # ADMINISTRATOR can execute after approval
    csrf_adm = _login("admin_4135@recon.in")
    res_exec = client.post(f"/api/recoveries/{rec.id}/execute", headers={"X-CSRF-Token": csrf_adm})
    assert res_exec.status_code == 200
    assert res_exec.json()["execution_status"] == "COMPLETED"
