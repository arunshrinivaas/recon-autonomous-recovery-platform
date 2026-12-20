"""Milestone 4.10.1 regression tests for RL-410-01, UX-410-01, and QA-410-01."""

import asyncio
import json
import uuid
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.main import app
from backend.app.models.incident import Incident
from backend.app.models.transaction import Transaction
from backend.app.models.worker_heartbeat import WorkerHeartbeat
from backend.app.services.auth_service import AuthService
from backend.app.services.monitoring_worker import ContinuousMonitorWorker


def test_rl_410_01_worker_stop_skips_unmigrated_or_idle_db(tmp_path):
    """ContinuousMonitorWorker.stop() must not hang or fail on unmigrated/idle DBs."""
    worker = ContinuousMonitorWorker()
    assert worker.cycles_completed == 0
    # Idle worker stop returns immediately without DB write
    asyncio.run(worker.stop())

    # Unmigrated SQLite DB skips heartbeat safely
    eng = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    with Session(eng) as s:
        worker._write_heartbeat(s, status="HEALTHY")
    eng.dispose()


def test_ux_410_01_and_qa_410_01_system_health_semantics(db_session: Session, monkeypatch):
    """Verify overall_health and last_investigation_mode under RECON_RUNTIME_ROLE=api."""
    run = uuid.uuid4().hex[:6]
    admin = AuthService(db_session).create_operator(
        email=f"admin_{run}@recon.local",
        name="Admin 410",
        password="AdminStrongPassword123!",
        role="VIEWER",
    )

    # Seed healthy worker heartbeat and an investigated incident
    now = utc_now()
    db_session.add(
        WorkerHeartbeat(
            id=f"whb_{run}",
            worker_id=f"worker-{run}",
            role="worker",
            status="HEALTHY",
            kafka_connected=True,
            kafka_groups_healthy=3,
            kafka_groups_total=3,
            consumers_json=json.dumps([{"consumer_group": "g1", "healthy": True}]),
            last_cycle_at=now,
            last_heartbeat_at=now,
            updated_at=now,
        )
    )
    txn = Transaction(
        id=f"txn_{run}",
        provider_transaction_id=f"pay_{run}",
        merchant_reference=f"MREF-{run}",
        amount=100,
        currency="INR",
        payment_status="SUCCEEDED",
        payment_method="UPI",
        gateway_name="SIM",
        psp_bank="SIM",
        is_synthetic=True,
        data_origin="SYNTHETIC",
        created_at=now,
        updated_at=now,
    )
    db_session.add(txn)
    db_session.flush()
    db_session.add(
        Incident(
            id=f"inc_{run}",
            transaction_id=txn.id,
            incident_type="MISSING_ORDER",
            severity="HIGH",
            status="AWAITING_APPROVAL",
            description="Test incident",
            evidence_json="{}",
            rca_json=json.dumps({"analysis_mode": "DETERMINISTIC_FALLBACK"}),
            detected_at=now,
            updated_at=now,
        )
    )
    db_session.commit()

    monkeypatch.setattr(settings, "runtime_role", "api")
    monkeypatch.setattr(settings, "event_bus_mode", "simulated")
    monkeypatch.setattr(settings, "llm_routing_enabled", False)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"email": admin.email, "password": "AdminStrongPassword123!"}).status_code == 200
        res1 = client.get("/api/system/health")
        assert res1.status_code == 200
        data1 = res1.json()
        assert data1["overall_health"] == "HEALTHY"
        assert data1["worker_status"] == "HEALTHY"
        assert data1["ai_mode"] == "DETERMINISTIC_FALLBACK"
        assert data1["ai_health"]["last_investigation_mode"] == "DETERMINISTIC_FALLBACK"

        # When live LLM routing IS enabled but provider is unavailable -> DEGRADED
        monkeypatch.setattr(settings, "llm_routing_enabled", True)
        res2 = client.get("/api/system/health")
        assert res2.status_code == 200
        assert res2.json()["overall_health"] == "DEGRADED"
