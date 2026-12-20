"""Tests for Demo Showcase 8-Scenario Pack, Decision Recommendations & Safety Controls."""

from decimal import Decimal

from backend.app.config import settings
from backend.app.models.transaction import Transaction


def test_showcase_seed_and_reset_preserves_other_origins(auth_client, db_session):
    # Create an unrelated AUREN/SYNTHETIC transaction that must never be touched by showcase reset
    keep = Transaction(
        id="txn_keep_live_01",
        provider_transaction_id="pay_keep_live_01",
        merchant_reference="AUR-KEEP-01",
        correlation_id="live-keep-01",
        amount=Decimal("999.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        data_origin="AUREN",
        is_synthetic=False,
    )
    db_session.add(keep)
    db_session.commit()

    res = auth_client.post("/api/demo/showcase/seed")
    assert res.status_code == 200
    body = res.json()
    assert body["seeded"] == 8
    assert body["total_showcase_scenarios"] == 8

    # Idempotent second seed
    res2 = auth_client.post("/api/demo/showcase/seed")
    assert res2.status_code == 200
    assert res2.json()["seeded"] == 0
    assert res2.json()["already_present"] == 8

    txns = auth_client.get("/api/transactions?limit=50").json()["items"]
    showcase_txns = [t for t in txns if t["data_origin"] == "DEMO_SHOWCASE"]
    assert len(showcase_txns) == 8

    # Verify decision recommendations across all 4 categories (APPROVE, REJECT, WAIT, ESCALATE)
    decisions = set()
    for t in showcase_txns:
        detail = auth_client.get(f"/api/transactions/{t['id']}").json()
        rec_dec = detail["rca"]["decision_recommendation"]
        decisions.add(rec_dec["recommended_decision"])
        assert rec_dec["explanation"]
        assert isinstance(rec_dec["preconditions"], list)
        assert isinstance(rec_dec["risks_of_proceeding"], list)

    assert decisions == {"APPROVE", "REJECT", "WAIT", "ESCALATE"}

    # Stale scenario (sc_08) must report diagnosis_stale=True
    sc08 = auth_client.get("/api/transactions/txn_sc_08_stale_ev").json()
    assert sc08["diagnosis_stale"] is True

    # Reset removes ONLY DEMO_SHOWCASE, preserving AUREN/SYNTHETIC records
    rst = auth_client.post("/api/demo/showcase/reset")
    assert rst.status_code == 200
    assert rst.json()["removed_transactions"] == 8
    assert db_session.get(Transaction, "txn_keep_live_01") is not None


def test_showcase_safety_guards_approval_rejection_and_production_block(auth_client, monkeypatch):
    assert auth_client.post("/api/demo/showcase/seed").status_code == 200

    # 1. Approval does NOT execute recovery
    app = auth_client.post("/api/recoveries/rec_sc_01_missing_order/approve", json={"note": "Approved for test"})
    assert app.status_code == 200
    assert app.json()["approval_status"] == "APPROVED"
    assert app.json()["execution_status"] == "NOT_STARTED"

    # 2. Rejected recovery cannot be executed
    rej = auth_client.post("/api/recoveries/rec_sc_07_curr_mismatch/reject", json={"reason": "Currency mismatch"})
    assert rej.status_code == 200
    assert rej.json()["approval_status"] == "REJECTED"
    exec_rej = auth_client.post("/api/recoveries/rec_sc_07_curr_mismatch/execute", json={})
    assert exec_rej.status_code in (400, 403, 409, 422)

    # 3. Stale recovery (sc_08) cannot be approved while evidence is stale
    stale_app = auth_client.post("/api/recoveries/rec_sc_08_stale_ev/approve", json={"note": "Try stale"})
    assert stale_app.status_code == 409

    # 4. Pending/WAIT recovery (sc_04) cannot execute without approval
    wait_exec = auth_client.post("/api/recoveries/rec_sc_04_pending_pay/execute", json={})
    assert wait_exec.status_code in (400, 403, 409, 422)

    # 5. PRODUCTION guard blocks showcase seed/reset
    monkeypatch.setattr(settings, "environment", "PRODUCTION")
    assert auth_client.post("/api/demo/showcase/seed").status_code == 403
    assert auth_client.post("/api/demo/showcase/reset").status_code == 403
