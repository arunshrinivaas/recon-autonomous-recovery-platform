from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.seed.demo_data import seed_demo_data


def test_health_and_dashboard_contracts(auth_client: TestClient, db_session: Session):
    seed_demo_data(db_session)

    health = auth_client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["database"] == "connected"

    summary = auth_client.get("/api/dashboard/summary")
    assert summary.status_code == 200
    data = summary.json()
    assert data["environment"] == "DEMO"
    assert data["metrics"]["transactions_monitored"] == 5
    assert data["metrics"]["transactions_requiring_attention"] == 4


def test_transactions_endpoints_and_pagination(auth_client: TestClient, db_session: Session):
    seed_demo_data(db_session)

    res = auth_client.get("/api/transactions?limit=2&offset=0")
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 5
    assert len(payload["items"]) == 2

    detail = auth_client.get("/api/transactions/txn_1002")
    assert detail.status_code == 200
    assert detail.json()["merchant_reference"] == "TXN-1002"
    assert detail.json()["issue_type"] == "MISSING_ORDER"

    not_found = auth_client.get("/api/transactions/nonexistent")
    assert not_found.status_code == 404
