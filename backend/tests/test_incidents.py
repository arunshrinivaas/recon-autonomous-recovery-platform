from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models.incident import Incident
from backend.app.seed.demo_data import seed_demo_data


def test_repeated_scanning_without_duplicate_incidents(
    auth_client: TestClient, db_session: Session
):
    seed_demo_data(db_session)
    initial_count = db_session.scalar(select(func.count()).select_from(Incident))
    assert initial_count == 4

    # Scan repeatedly via API
    scan1 = auth_client.post("/api/transactions/scan")
    assert scan1.status_code == 200
    assert scan1.json()["incidents_created"] == 0
    assert scan1.json()["incidents_existing"] == 4

    scan2 = auth_client.post("/api/transactions/scan")
    assert scan2.status_code == 200
    assert scan2.json()["incidents_created"] == 0

    final_count = db_session.scalar(select(func.count()).select_from(Incident))
    assert final_count == 4


def test_incident_investigate_and_evidence_endpoints(
    auth_client: TestClient, db_session: Session
):
    seed_demo_data(db_session)

    incidents_res = auth_client.get("/api/incidents")
    assert incidents_res.status_code == 200
    items = incidents_res.json()["items"]
    assert len(items) == 4

    inc_id = items[0]["id"]
    investigate_res = auth_client.post(f"/api/incidents/{inc_id}/investigate")
    assert investigate_res.status_code == 200
    assert investigate_res.json()["status"] == "AWAITING_APPROVAL"

    evidence_res = auth_client.get(f"/api/incidents/{inc_id}/evidence")
    assert evidence_res.status_code == 200
    assert "checks" in evidence_res.json()["evidence"]
