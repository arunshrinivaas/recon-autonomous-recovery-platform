"""Milestone 4.8.3: Cross-system recovery lifecycle, security, negative, and ordering tests."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.database import utc_now
from backend.app.main import app
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.auren_client import (
    AurenClientError,
    AurenTimeoutError,
    AurenUnavailableError,
)
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.auth_service import AuthService
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _seed_auren_missing_order(
    db: Session,
    *,
    amount: Decimal = Decimal("4500.00"),
    currency: str = "INR",
    payment_status: str = "SUCCEEDED",
    items: list[dict] | None = None,
) -> tuple[Transaction, Incident, Recovery]:
    run = uuid.uuid4().hex[:8]
    mref = f"AUR-483-{run.upper()}"
    prov_id = f"pay_auren_{run}"
    txn = Transaction(
        id=f"auren_{prov_id}",
        provider_transaction_id=prov_id,
        merchant_reference=mref,
        correlation_id=f"corr_483_{run}",
        amount=amount,
        currency=currency,
        payment_status=payment_status,
        payment_method="SIMULATED",
        gateway_name="AUREN-SIM",
        psp_bank="AUREN-SIM",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(txn)
    db.flush()

    envelope = {
        "event_id": f"evt_{run}",
        "event_version": "1.0",
        "event_type": "payment.succeeded",
        "producer": "AUREN",
        "merchant_reference": mref,
        "correlation_id": txn.correlation_id,
        "amount_paise": int(amount * 100),
        "currency": currency,
        "payload": {
            "provider_transaction_id": prov_id,
            "merchant_reference": mref,
            "amount_paise": int(amount * 100),
            "currency": currency,
            "items": items
            if items is not None
            else [
                {
                    "variant_id": "var_1",
                    "quantity": 1,
                    "unit_price_paise": int(amount * 100),
                    "line_total_paise": int(amount * 100),
                    "currency": currency,
                }
            ],
        },
    }
    inc = Incident(
        id=f"inc_{run}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="AUREN missing order test",
        evidence_json='{"source_system": "AUREN"}',
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    import json

    inc.evidence_json = json.dumps({"source_system": "AUREN", "auren_envelope": envelope})
    db.add(inc)
    db.flush()

    rec = Recovery(
        id=f"rec_{run}",
        incident_id=inc.id,
        idempotency_key=f"idem_483_{run}",
        proposed_action=f"Reconstruct {mref}",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        reason="Missing order after payment",
        expected_result="Verified state via AUREN internal recovery API",
        risk="MEDIUM",
        approval_status="PENDING",
        execution_status="NOT_STARTED",
        verification_status="PENDING",
    )
    db.add(rec)
    db.commit()
    return txn, inc, rec


# --- Phase 3: Negative & Security Scenarios ---


def test_negative_unapproved_and_viewer_rbac(db_session: Session):
    """1 & 2: Unapproved execution rejected (403); Viewer cannot approve or execute (403)."""
    _, _, rec = _seed_auren_missing_order(db_session)

    # 1. Direct unapproved execute rejected
    with pytest.raises(RecoveryError) as exc:
        RecoveryExecutor(db_session).execute(rec.id, actor="admin@recon.local")
    assert exc.value.status_code == 403

    # 2. Viewer RBAC via API
    auth = AuthService(db_session)
    viewer = auth.create_operator(
        email=f"viewer_{uuid.uuid4().hex[:6]}@recon.local",
        name="Test Viewer",
        password="ViewerStrongPassword123!",
        role="VIEWER",
    )
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": viewer.email, "password": "ViewerStrongPassword123!"},
        )
        assert login.status_code == 200
        csrf = login.cookies.get("recon_csrf_token") or ""
        r_app = client.post(
            f"/api/recoveries/{rec.id}/approve",
            headers={"X-CSRF-Token": csrf},
        )
        assert r_app.status_code == 403
        r_exec = client.post(
            f"/api/recoveries/{rec.id}/execute",
            headers={"X-CSRF-Token": csrf},
        )
        assert r_exec.status_code == 403


def test_negative_duplicate_approval_and_duplicate_execution(db_session: Session):
    """3 & 4: Duplicate approval returns 409; duplicate execution is idempotent."""
    txn, inc, rec = _seed_auren_missing_order(db_session)
    ex = RecoveryExecutor(db_session)
    ex.approve(rec.id, approver_identity="approver@recon.local")

    with pytest.raises(RecoveryError) as exc_dup:
        ex.approve(rec.id, approver_identity="approver@recon.local")
    assert exc_dup.value.status_code == 409

    with (
        patch("backend.app.services.recovery_executor.auren_recovery_client.reconstruct_order") as mock_rec,
        patch("backend.app.services.recovery_executor.auren_recovery_client.verify_order") as mock_ver,
    ):
        mock_rec.return_value = {"status": "RECONSTRUCTED", "order_id": "ord_1"}
        mock_ver.return_value = {
            "order_exists": True,
            "currency": "INR",
            "total_paise": 450000,
            "order_status": "CONFIRMED",
        }
        first = ex.execute(rec.id, actor="exec@recon.local")
        assert first.execution_status == "COMPLETED"
        assert first.verification_status == "VERIFIED"

        # Second execute returns existing idempotent result without calling AUREN again
        second = ex.execute(rec.id, actor="exec@recon.local")
        assert second.execution_status == "COMPLETED"
        assert second.verification_status == "VERIFIED"
        assert mock_rec.call_count == 1
        assert mock_ver.call_count == 1


def test_negative_service_token_mismatch_and_auren_failures(db_session: Session):
    """5, 6, 7, 8: Invalid token, bad merchant/context, currency mismatch, and AUREN 503/504."""
    # 5. Invalid/expired service token (401/403 from AUREN) -> FAILED, recoverable
    _, _, rec5 = _seed_auren_missing_order(db_session)
    ex = RecoveryExecutor(db_session)
    ex.approve(rec5.id, approver_identity="approver@recon.local")
    with patch(
        "backend.app.services.recovery_executor.auren_recovery_client.reconstruct_order",
        side_effect=AurenClientError(401, "Invalid service token"),
    ):
        with pytest.raises(RecoveryError) as e5:
            ex.execute(rec5.id, actor="exec@recon.local")
        assert e5.value.status_code == 401
    db_session.refresh(rec5)
    assert rec5.execution_status == "FAILED"
    assert rec5.verification_status != "VERIFIED"

    # 6 & 7. Amount/currency mismatch or missing items -> BLOCKED / AWAITING_MANUAL_INTERVENTION
    _, _, rec7 = _seed_auren_missing_order(
        db_session,
        items=[{"variant_id": "var_1", "quantity": 1, "unit_price_paise": 100, "line_total_paise": 100, "currency": "USD"}],
    )
    ex.approve(rec7.id, approver_identity="approver@recon.local")
    with pytest.raises(RecoveryError) as e7:
        ex.execute(rec7.id, actor="exec@recon.local")
    assert e7.value.status_code == 422
    db_session.refresh(rec7)
    assert rec7.execution_status == "AWAITING_MANUAL_INTERVENTION"
    assert rec7.verification_status == "BLOCKED"

    # 8. AUREN timeout (504) -> PENDING_CONFIRMATION + AWAITING_EXTERNAL_CONFIRMATION
    _, _, rec8 = _seed_auren_missing_order(db_session)
    ex.approve(rec8.id, approver_identity="approver@recon.local")
    with patch(
        "backend.app.services.recovery_executor.auren_recovery_client.reconstruct_order",
        side_effect=AurenTimeoutError("Timed out"),
    ):
        with pytest.raises(RecoveryError) as e8:
            ex.execute(rec8.id, actor="exec@recon.local")
        assert e8.value.status_code == 504
    db_session.refresh(rec8)
    assert rec8.execution_status == "PENDING_CONFIRMATION"
    assert rec8.verification_status == "AWAITING_EXTERNAL_CONFIRMATION"

    # 8b. AUREN 503 unavailable -> FAILED
    _, _, rec8b = _seed_auren_missing_order(db_session)
    ex.approve(rec8b.id, approver_identity="approver@recon.local")
    with patch(
        "backend.app.services.recovery_executor.auren_recovery_client.reconstruct_order",
        side_effect=AurenUnavailableError("AUREN down"),
    ):
        with pytest.raises(RecoveryError) as e8b:
            ex.execute(rec8b.id, actor="exec@recon.local")
        assert e8b.value.status_code == 503
    db_session.refresh(rec8b)
    assert rec8b.execution_status == "FAILED"


def test_negative_kafka_outage_and_contradiction_not_falsely_closed(db_session: Session):
    """9 & 10: Delayed/duplicated outcome events do not falsely close contradiction incidents."""
    run = uuid.uuid4().hex[:8]
    mref = f"AUR-CON-{run}"
    pay_ref = f"pay_con_{run}"

    project_auren_event(
        db_session,
        {
            "event_id": f"evt_1_{run}",
            "event_version": "1.0",
            "event_type": "payment.succeeded",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": pay_ref,
            "merchant_reference": mref,
            "correlation_id": f"corr_{run}",
            "payment_reference": pay_ref,
            "transaction_id": pay_ref,
            "amount_paise": 250000,
            "currency": "INR",
            "status": "SUCCEEDED",
            "payload": {"provider_transaction_id": pay_ref, "merchant_reference": mref, "amount_paise": 250000, "currency": "INR"},
        },
        grace_seconds=0,
    )
    project_auren_event(
        db_session,
        {
            "event_id": f"evt_2_{run}",
            "event_version": "1.0",
            "event_type": "payment.failed",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": pay_ref,
            "merchant_reference": mref,
            "correlation_id": f"corr_{run}",
            "payment_reference": pay_ref,
            "transaction_id": pay_ref,
            "amount_paise": 250000,
            "currency": "INR",
            "status": "FAILED",
            "payload": {"provider_transaction_id": pay_ref, "merchant_reference": mref, "amount_paise": 250000, "currency": "INR"},
        },
    )
    # Delayed order.created arrives -> contradiction incident must NOT be falsely closed!
    project_auren_event(
        db_session,
        {
            "event_id": f"evt_3_{run}",
            "event_version": "1.0",
            "event_type": "order.created",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": f"ord_{run}",
            "order_id": f"ord_{run}",
            "merchant_reference": mref,
            "correlation_id": f"corr_{run}",
            "payment_reference": pay_ref,
            "transaction_id": pay_ref,
            "amount_paise": 250000,
            "currency": "INR",
            "status": "CONFIRMED",
            "payload": {"provider_transaction_id": pay_ref, "merchant_reference": mref, "order_id": f"ord_{run}", "amount_paise": 250000, "currency": "INR"},
        },
        topic="recon.orders.events",
    )
    con_inc = db_session.scalar(
        select(Incident).where(
            Incident.incident_type == "PAYMENT_STATE_CONTRADICTION",
            Incident.transaction_id == f"auren_{pay_ref}",
        )
    )
    assert con_inc is not None
    assert con_inc.status != "RESOLVED"


# --- Phase 4: Race & Event-Ordering Validation ---


def test_phase4_event_ordering_and_grace_period(db_session: Session):
    """Evaluate normal, reversed, delayed, and duplicate delivery with 5s grace period."""
    # 1. Normal order (payment.succeeded then order.created within 5s grace) -> 0 incidents
    r1 = uuid.uuid4().hex[:8]
    m1, p1, o1 = f"AUR-ORD1-{r1}", f"pay_1_{r1}", f"ord_1_{r1}"
    res_p1 = project_auren_event(
        db_session,
        {
            "event_id": f"e_p1_{r1}",
            "event_version": "1.0",
            "event_type": "payment.succeeded",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": p1,
            "merchant_reference": m1,
            "correlation_id": f"c_{r1}",
            "payment_reference": p1,
            "transaction_id": p1,
            "amount_paise": 100000,
            "currency": "INR",
            "status": "SUCCEEDED",
            "payload": {"provider_transaction_id": p1, "merchant_reference": m1, "amount_paise": 100000, "currency": "INR"},
        },
        grace_seconds=5,
    )
    assert res_p1["action"] == "AWAITING_ORDER_GRACE"
    project_auren_event(
        db_session,
        {
            "event_id": f"e_o1_{r1}",
            "event_version": "1.0",
            "event_type": "order.created",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": o1,
            "order_id": o1,
            "merchant_reference": m1,
            "correlation_id": f"c_{r1}",
            "payment_reference": p1,
            "transaction_id": p1,
            "amount_paise": 100000,
            "currency": "INR",
            "status": "CONFIRMED",
            "payload": {"provider_transaction_id": p1, "merchant_reference": m1, "order_id": o1, "amount_paise": 100000, "currency": "INR"},
        },
        topic="recon.orders.events",
    )
    assert db_session.scalars(select(Incident).where(Incident.transaction_id == f"auren_{p1}")).all() == []

    # 2. Reversed order (order.created then payment.succeeded) -> RECONCILED, 0 incidents
    r2 = uuid.uuid4().hex[:8]
    m2, p2, o2 = f"AUR-ORD2-{r2}", f"pay_2_{r2}", f"ord_2_{r2}"
    res_o2 = project_auren_event(
        db_session,
        {
            "event_id": f"e_o2_{r2}",
            "event_version": "1.0",
            "event_type": "order.created",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": o2,
            "order_id": o2,
            "merchant_reference": m2,
            "correlation_id": f"c_{r2}",
            "payment_reference": p2,
            "transaction_id": p2,
            "amount_paise": 100000,
            "currency": "INR",
            "status": "CONFIRMED",
            "payload": {"provider_transaction_id": p2, "merchant_reference": m2, "order_id": o2, "amount_paise": 100000, "currency": "INR"},
        },
        topic="recon.orders.events",
    )
    assert res_o2["action"] == "ORDER_PROJECTED_AWAITING_PAYMENT"
    res_p2 = project_auren_event(
        db_session,
        {
            "event_id": f"e_p2_{r2}",
            "event_version": "1.0",
            "event_type": "payment.succeeded",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": p2,
            "merchant_reference": m2,
            "correlation_id": f"c_{r2}",
            "payment_reference": p2,
            "transaction_id": p2,
            "amount_paise": 100000,
            "currency": "INR",
            "status": "SUCCEEDED",
            "payload": {"provider_transaction_id": p2, "merchant_reference": m2, "amount_paise": 100000, "currency": "INR"},
        },
        grace_seconds=5,
    )
    assert res_p2["action"] == "RECONCILED"
    assert db_session.scalars(select(Incident).where(Incident.transaction_id == f"auren_{p2}")).all() == []

    # 3. Duplicate payment.succeeded (new event_id) and duplicate order.created -> idempotent, 0 incidents
    res_dup_p2 = project_auren_event(
        db_session,
        {
            "event_id": f"e_p2_dup_{r2}",
            "event_version": "1.0",
            "event_type": "payment.succeeded",
            "occurred_at": utc_now().isoformat(),
            "producer": "AUREN",
            "aggregate_id": p2,
            "merchant_reference": m2,
            "correlation_id": f"c_{r2}",
            "payment_reference": p2,
            "transaction_id": p2,
            "amount_paise": 100000,
            "currency": "INR",
            "status": "SUCCEEDED",
            "payload": {"provider_transaction_id": p2, "merchant_reference": m2, "amount_paise": 100000, "currency": "INR"},
        },
        grace_seconds=5,
    )
    assert res_dup_p2["action"] == "IDEMPOTENT_PAYMENT_STATE"
