"""Tests for Milestone 4.14: Controlled Demo Simulation & Reporting API."""

import time

from backend.app.services.demo_runner import demo_manager


def test_demo_run_requires_auth_and_permission(client, db_session):
    unauth = client.post(
        "/api/demo/runs/start",
        json={"duration_minutes": 10, "target_transactions": 1500, "incident_scenarios_target": 10},
    )
    assert unauth.status_code == 401
    assert client.get("/api/demo/runs/current").status_code == 401


def test_demo_run_lifecycle_stop_and_report(auth_client, db_session, monkeypatch):
    async def _fake_execute(state):
        state.transactions_generated = 12
        state.successful_checkouts = 10
        state.faults_injected = 2
        state.logs_generated = 120
        state.status = "COMPLETED"
        demo_manager._persist_report(state)

    monkeypatch.setattr(demo_manager, "_execute_run", _fake_execute)

    res = auth_client.post(
        "/api/demo/runs/start",
        json={"duration_minutes": 10, "target_transactions": 1500, "incident_scenarios_target": 10},
    )
    assert res.status_code == 200
    run_id = res.json()["run_id"]

    # Wait briefly for fake async task
    for _ in range(10):
        cur = auth_client.get("/api/demo/runs/current").json()
        if cur["run"] and cur["run"]["status"] == "COMPLETED":
            break
        time.sleep(0.05)

    rep = auth_client.get(f"/api/demo/runs/{run_id}/report")
    assert rep.status_code == 200
    body = rep.json()
    assert body["run_id"] == run_id
    assert body["transactions_generated"] == 12
    assert body["logs_generated"] == 120
    assert body["payment_mode"] == "SIMULATED (AUREN-SIM)"
    assert "recovery_summary" in body
    assert "worker_health" in body


def test_correlation_deadline_defers_under_kafka_lag(db_session):
    from datetime import timedelta
    from backend.app.models.auren_correlation import AurenCorrelationState
    from backend.app.models.transaction import Transaction
    from backend.app.services.auren_projector import evaluate_expired_auren_correlations
    from backend.app.database import utc_now

    now = utc_now()
    txn = Transaction(
        id="txn_lag_test_01",
        merchant_reference="AUREN-LAG-01",
        correlation_id="corr-lag-01",
        provider_transaction_id="pay_lag_01",
        amount=1200,
        currency="INR",
        payment_method="UPI",
        payment_status="SUCCEEDED",
        data_origin="AUREN",
    )
    db_session.add(txn)
    corr = AurenCorrelationState(
        id="corr_lag_row_01",
        merchant_reference="AUREN-LAG-01",
        correlation_id="corr-lag-01",
        transaction_id=txn.id,
        payment_state="SUCCEEDED",
        order_state="UNKNOWN",
        resolution_state="AWAITING_ORDER",
        first_seen_at=now - timedelta(seconds=15),
        deadline_at=now - timedelta(seconds=1),
    )
    db_session.add(corr)
    db_session.commit()

    # While Kafka consumer lag > 0 and age < 60s, MISSING_ORDER must be deferred
    raised_with_lag = evaluate_expired_auren_correlations(
        db_session,
        consumer_lag=5,
    )
    assert raised_with_lag == 0
    db_session.refresh(corr)
    assert corr.resolution_state == "AWAITING_ORDER"
    assert corr.deadline_at is not None
    assert corr.deadline_at.replace(tzinfo=None) > now.replace(tzinfo=None) - timedelta(seconds=1)

    # Once the deferred deadline expires and lag drains to 0, MISSING_ORDER is raised
    corr.deadline_at = now - timedelta(seconds=1)
    db_session.commit()
    raised_no_lag = evaluate_expired_auren_correlations(
        db_session,
        consumer_lag=0,
    )
    assert raised_no_lag == 1
    db_session.refresh(corr)
    assert corr.resolution_state == "INCIDENT_RAISED"


def test_demo_runner_demo_inventory_pool_and_stock_error_tracking(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from backend.app.config import settings
    from backend.app.services.demo_runner import DemoRunState

    monkeypatch.setattr(settings, "auren_service_token", "test-service-token")

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"variant_ids": ["demo_var_1", "demo_var_2"]}

    fake_client = MagicMock()
    fake_client.post = AsyncMock(return_value=fake_resp)

    vids = asyncio.run(demo_manager._fetch_in_stock_variants(fake_client, "http://auren-backend:8000"))
    assert vids == ["demo_var_1", "demo_var_2"]
    fake_client.post.assert_awaited_once()
    call_args = fake_client.post.call_args
    assert "/api/v1/internal/recovery/ensure-demo-inventory" in call_args.args[0]

    state = DemoRunState(
        run_id="run_test_stock",
        duration_minutes=10,
        target_transactions=1500,
        incident_scenarios_target=10,
        started_by="operator",
        stock_cart_errors=3,
        errors_count=1,
    )
    snap = demo_manager.build_status_snapshot(state)
    assert snap["stock_cart_errors"] == 3
    assert snap["errors_count"] == 1
