from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.seed.demo_data import run_reproducible_demo_scenario


def _login_headers(client: TestClient) -> dict[str, str]:
    return {}


def test_500_transaction_demo_and_autonomous_e2e_recovery(
    auth_client: TestClient, db_session: Session
):
    client = auth_client
    # 1. Run reproducible 500-transaction scenario
    result = run_reproducible_demo_scenario(db_session, total_transactions=500)
    assert result["transactions_seeded"] == 500
    assert result["outbox_events_processed"] == 500

    # 2. Verify dashboard summary & system health
    summary = client.get("/api/dashboard/summary").json()
    assert summary["metrics"]["transactions_monitored"] == 500
    assert summary["metrics"]["transactions_requiring_attention"] == 6

    health = client.get("/api/system/health").json()
    assert health["database_health"] == "HEALTHY"
    assert health["kafka_health"] == "DEGRADED"
    assert len(health["recent_deployments"]) == 1

    # 3. Inspect a missing-order transaction (txn_sim_0495)
    detail = client.get("/api/transactions/txn_sim_0495").json()
    assert detail["rca"] is not None
    assert len(detail["agent_trace"]) == 5
    rec_id = detail["recoveries"][0]["id"]

    # 4. Execution without approval must fail (403)
    unauth_exec = client.post(f"/api/recoveries/{rec_id}/execute")
    assert unauth_exec.status_code == 403

    headers = _login_headers(client)
    unapproved_exec = client.post(
        f"/api/recoveries/{rec_id}/execute", headers=headers
    )
    assert unapproved_exec.status_code == 403

    # 5. Approve & execute idempotently
    approve_res = client.post(
        f"/api/recoveries/{rec_id}/approve", headers=headers
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["approval_status"] == "APPROVED"

    # Replayed approval must be rejected (409)
    replay_approve = client.post(
        f"/api/recoveries/{rec_id}/approve", headers=headers
    )
    assert replay_approve.status_code == 409

    exec_res1 = client.post(
        f"/api/recoveries/{rec_id}/execute", headers=headers
    )
    assert exec_res1.status_code == 200
    assert exec_res1.json()["execution_status"] == "COMPLETED"
    assert exec_res1.json()["verification_status"] == "VERIFIED"

    # Repeated execution must be idempotent (no duplicate order)
    exec_res2 = client.post(
        f"/api/recoveries/{rec_id}/execute", headers=headers
    )
    assert exec_res2.status_code == 200
    orders_for_495 = db_session.scalars(
        select(Order).where(Order.merchant_reference == "TXN-SIM-0495")
    ).all()
    assert len(orders_for_495) == 1


def test_pending_payment_cannot_be_reconstructed_as_paid_order(
    auth_client: TestClient, db_session: Session
):
    client = auth_client
    run_reproducible_demo_scenario(db_session, total_transactions=500)
    headers = _login_headers(client)

    # txn_sim_0498 is PENDING_PAYMENT
    detail = client.get("/api/transactions/txn_sim_0498").json()
    rec_id = detail["recoveries"][0]["id"]
    rec = db_session.get(Recovery, rec_id)
    assert rec is not None
    assert rec.operation_type == "MONITOR_PENDING"

    client.post(f"/api/recoveries/{rec_id}/approve", headers=headers)
    exec_res = client.post(f"/api/recoveries/{rec_id}/execute", headers=headers)
    assert exec_res.status_code == 200
    assert exec_res.json()["verification_status"] == "AWAITING_EXTERNAL_CONFIRMATION"


def test_continuous_ingestion_outbox_deduplication(auth_client: TestClient, db_session: Session):
    client = auth_client
    payload = {
        "provider_transaction_id": "ch_live_9001",
        "merchant_reference": "TXN-LIVE-9001",
        "amount": "199.00",
        "currency": "USD",
        "payment_status": "SUCCEEDED",
        "idempotency_key": "idem_live_9001",
    }
    r1 = client.post("/api/transactions", json=payload)
    assert r1.status_code == 201
    assert r1.json()["issue_type"] == "MISSING_ORDER"

    # Duplicate ingestion of same provider_transaction_id must deduplicate
    r2 = client.post("/api/transactions", json=payload)
    assert r2.status_code == 201
    assert r2.json()["id"] == r1.json()["id"]
    assert db_session.scalar(select(func.count()).select_from(Recovery)) == 1
