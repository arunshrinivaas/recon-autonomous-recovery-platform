"""Targeted tests for Milestone 4.13.1: Prechecks, Inventory Safety, and Incident Audit API."""

import json
import uuid
from decimal import Decimal

import pytest

from backend.app.database import SessionLocal, utc_now
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _seed_auren_case(
    db,
    *,
    payment_status: str = "SUCCEEDED",
    operation_type: str = "RECONSTRUCT_ORDER",
    payload: dict | None = None,
    amount: Decimal = Decimal("1500.00"),
) -> tuple[Transaction, Incident, Recovery]:
    suffix = uuid.uuid4().hex[:8]
    txn = Transaction(
        id=f"txn_m413_{suffix}",
        provider_transaction_id=f"pay_m413_{suffix}",
        merchant_reference=f"AUR-M413-{suffix}",
        idempotency_key=f"idem_m413_{suffix}",
        amount=amount,
        currency="INR",
        payment_status=payment_status,
        data_origin="AUREN",
        correlation_id=f"corr_m413_{suffix}",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(txn)
    db.flush()

    ev = {
        "source_system": "AUREN",
        "auren_envelope": {
            "amount_paise": int(amount * 100),
            "currency": "INR",
            "payload": payload if payload is not None else {},
        },
    }
    inc = Incident(
        id=f"inc_m413_{suffix}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Test M413 incident",
        evidence_json=json.dumps(ev),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(inc)
    db.flush()

    rec = Recovery(
        id=f"rec_m413_{suffix}",
        incident_id=inc.id,
        idempotency_key=f"idem_rec_m413_{suffix}",
        proposed_action=f"Execute {operation_type}",
        operation_type=operation_type,
        target="auren_commerce_api",
        reason="Test reason",
        expected_result="Verified state",
        risk="MEDIUM",
        compensation_strategy="Rollback",
        required_permission="recovery:execute",
        approval_status="PENDING",
        execution_status="NOT_STARTED",
        verification_status="PENDING",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(rec)
    db.commit()
    return txn, inc, rec


def test_precheck_blocks_missing_auren_items_and_execute_enforces(db_session):
    _, _, rec = _seed_auren_case(db_session, operation_type="RECONSTRUCT_ORDER", payload={})
    executor = RecoveryExecutor(db_session)
    summary = executor.evaluate_prechecks(rec)
    assert summary["overall_status"] == "FAIL"
    assert summary["can_approve"] is False
    assert summary["can_execute"] is False
    auren_check = next(
        c for c in summary["checks"] if c["check_id"] == "auren_reconstruction_payload"
    )
    assert auren_check["status"] == "FAIL"
    assert auren_check["mandatory"] is True

    # Even if approved via API, execution revalidates and blocks safely
    executor.approve(rec, approver_identity="admin@recon.local")
    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec, actor="admin@recon.local")
    assert exc.value.status_code == 422
    assert rec.execution_status == "AWAITING_MANUAL_INTERVENTION"


def test_precheck_passes_valid_auren_items_and_revalidates_on_execute():
    valid_payload = {
        "items": [
            {
                "variant_id": "var_kurta_m",
                "quantity": 1,
                "unit_price_paise": 150000,
                "line_total_paise": 150000,
                "currency": "INR",
            }
        ],
        "shipping_paise": 0,
        "tax_paise": 0,
    }
    with SessionLocal() as db:
        txn, _, rec = _seed_auren_case(
            db, operation_type="RECONSTRUCT_ORDER", payload=valid_payload
        )
        executor = RecoveryExecutor(db)
        before = executor.evaluate_prechecks(rec)
        assert before["can_approve"] is True
        # Before approval, execution must still be blocked by unchecked approval
        assert before["can_execute"] is False
        appr_check = next(
            c for c in before["checks"] if c["check_id"] == "approval_recorded_and_valid"
        )
        assert appr_check["status"] == "NOT CHECKED"

        # Approve succeeds
        executor.approve(rec, approver_identity="admin@recon.local")
        after_approve = executor.evaluate_prechecks(rec)
        assert after_approve["overall_status"] == "PASS"
        assert after_approve["can_execute"] is True

        # Simulate state change between approval and execution (payment refunded)
        txn.payment_status = "REFUNDED"
        db.commit()
        with pytest.raises(RecoveryError) as exc:
            executor.execute(rec, actor="admin@recon.local")
        assert exc.value.status_code == 409
        msg = exc.value.message.lower()
        assert "evidence changed" in msg or "refunded" in msg


def test_release_inventory_refuses_missing_or_guessed_parameters(db_session):
    _, _, rec = _seed_auren_case(
        db_session,
        operation_type="RELEASE_INVENTORY",
        payload={},  # No variant_id or quantity
    )
    executor = RecoveryExecutor(db_session)
    summary = executor.evaluate_prechecks(rec)
    assert summary["overall_status"] == "FAIL"
    assert summary["can_approve"] is False
    inv_check = next(
        c for c in summary["checks"] if c["check_id"] == "auren_inventory_release_params"
    )
    assert inv_check["status"] == "FAIL"
    assert "variant_id" in inv_check["reason"]

    executor.approve(rec, approver_identity="admin@recon.local")
    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec, actor="admin@recon.local")
    assert exc.value.status_code == 422
    assert rec.execution_status == "AWAITING_MANUAL_INTERVENTION"


def test_unauthenticated_audit_and_prechecks_rejected(client, db_session):
    _, inc, rec = _seed_auren_case(db_session, payload={})
    assert client.get(f"/api/incidents/{inc.id}/audit").status_code == 401
    assert client.get(f"/api/recoveries/{rec.id}/prechecks").status_code == 401


def test_incident_audit_api_auth_and_scoping(auth_client, db_session):
    _, inc, _ = _seed_auren_case(db_session)
    inc_id = inc.id

    missing = auth_client.get("/api/incidents/inc_does_not_exist/audit")
    assert missing.status_code == 404

    resp = auth_client.get(f"/api/incidents/{inc_id}/audit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["incident_id"] == inc_id
    assert body["lifecycle_status"] == "AWAITING_APPROVAL"
    assert isinstance(body["items"], list)


def test_prechecks_api_endpoint_auth_and_read_only(auth_client, db_session):
    _, _, rec = _seed_auren_case(db_session, payload={})
    rec_id = rec.id

    resp = auth_client.get(f"/api/recoveries/{rec_id}/prechecks")
    assert resp.status_code == 200
    body = resp.json()
    assert body["recovery_id"] == rec_id
    assert body["can_approve"] is False
    assert body["can_execute"] is False
