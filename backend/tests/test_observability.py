"""Milestone 4.7.3 tests: AI provider health, readiness, structured logging, /metrics, and PII/secret safety."""

import json
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.telemetry import KafkaEvent
from backend.app.services.auth_service import AuthService
from backend.app.services.model_gateway import model_gateway
from backend.app.services.observability import log_operational_event, metrics


def _admin_headers(client: TestClient, db: Session) -> dict[str, str]:
    email = f"obs.admin.{uuid.uuid4().hex[:6]}@recon.in"
    pw = "ObsAdminPass!234"
    AuthService(db).create_operator(email=email, name="Obs Admin", password=pw, role="ADMINISTRATOR")
    r = client.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def test_openrouter_provider_health_circuit_cooldown_and_no_secret_leak(
    client: TestClient, db_session: Session, monkeypatch
):
    headers = _admin_headers(client, db_session)
    fake_secret = "sk-or-v1-supersecret-999999"
    monkeypatch.setenv("OPENROUTER_API_KEY", fake_secret)
    monkeypatch.setenv("OPENROUTER_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free")
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "llm_routing_enabled", True)

    model_gateway.provider_cooldowns.clear()
    model_gateway.last_failure_by_provider.clear()
    cb = model_gateway.provider_circuits["openrouter"]
    cb.failures = 0
    cb.opened_at = None

    # 1. Healthy OpenRouter active provider
    r1 = client.get("/api/system/health", headers=headers)
    assert r1.status_code == 200
    d1 = r1.json()
    assert fake_secret not in r1.text
    assert d1["ai_mode"] == "LIVE_AI"
    assert d1["ai_health"]["active_provider"] == "openrouter"
    assert d1["ai_health"]["active_model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert d1["ai_health"]["provider_available"] is True
    assert d1["ai_health"]["circuit_state"] == "CLOSED"
    assert d1["overall_health"] == "HEALTHY"

    # 2. Cooldown & failure category reflected accurately
    model_gateway._set_cooldown("openrouter", 30.0)
    model_gateway.record_provider_outcome(
        provider="openrouter",
        model="nvidia/nemotron-3-ultra-550b-a55b:free",
        ok=False,
        failure_classification="RATE_LIMIT",
    )
    r2 = client.get("/api/system/health", headers=headers)
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["ai_health"]["cooldown_active"] is True
    assert d2["ai_health"]["provider_available"] is False
    assert d2["ai_health"]["last_failure_category"] == "RATE_LIMIT"
    assert d2["ai_mode"] == "DETERMINISTIC_FALLBACK"
    assert d2["overall_health"] == "DEGRADED"

    # 3. Circuit breaker OPEN state reflected
    cb.failures = 3
    cb.opened_at = 1e12  # future monotonic -> OPEN
    r3 = client.get("/api/system/health", headers=headers)
    assert r3.json()["model_gateway_circuit"] == "OPEN"

    # Cleanup
    cb.failures = 0
    cb.opened_at = None
    model_gateway.provider_cooldowns.clear()
    model_gateway.last_failure_by_provider.clear()


def test_readiness_distinguishes_ai_degraded_from_db_outage(
    client: TestClient, db_session: Session, monkeypatch
):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "event_bus_mode", "simulated")

    # AI unavailable -> app is still READY (200) with ai_degraded=True
    r = client.get("/api/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["ready"] is True
    assert body["database"] == "connected"
    assert body["ai_available"] is False
    assert body["ai_degraded"] is True


def test_kafka_lag_reporting_metrics_and_low_cardinality_guard(
    client: TestClient, db_session: Session
):
    headers = _admin_headers(client, db_session)
    now = utc_now()
    db_session.add(
        KafkaEvent(
            id=f"kfk_obs_{uuid.uuid4().hex[:6]}",
            event_id=f"evt_obs_{uuid.uuid4().hex[:6]}",
            topic="recon.transactions.events",
            consumer_group="recon-incident-investigation",
            status="LAGGING",
            lag_count=75,
            timestamp=now - timedelta(seconds=10),
        )
    )
    db_session.commit()

    r_health = client.get("/api/system/health", headers=headers)
    assert r_health.status_code == 200
    assert r_health.json()["kafka_lag_total"] >= 75
    assert r_health.json()["kafka_health"] == "DEGRADED"

    # Prometheus /metrics endpoint exposes gauges and counters
    metrics.inc("recon_events_published_total", labels={"topic": "recon.transactions.events", "outcome": "ok"})
    r_met = client.get("/metrics")
    assert r_met.status_code == 200
    assert "recon_kafka_consumer_lag" in r_met.text
    assert "recon_dlq_depth" in r_met.text
    assert "recon_events_published_total" in r_met.text

    # High-cardinality / PII metric labels are rejected
    with pytest.raises(ValueError, match="forbidden"):
        metrics.inc("recon_bad_metric", labels={"customer_id": "cust_123"})
    with pytest.raises(ValueError, match="forbidden"):
        metrics.inc("recon_bad_metric", labels={"transaction_id": "txn_123"})


def test_structured_logging_preserves_correlation_and_redacts_secrets_and_pii(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-abc123")
    rec = log_operational_event(
        service="recon.test",
        event="unit_test_event",
        correlation_id="corr_obs_999",
        incident_id="inc_obs_1",
        duration_ms=12.345,
        outcome="ok",
        details={
            "note": "key=sk-or-secret-abc123 email=user@example.com phone=+919876543210",
        },
    )
    serialized = json.dumps(rec)
    assert rec["correlation_id"] == "corr_obs_999"
    assert rec["incident_id"] == "inc_obs_1"
    assert "sk-or-secret-abc123" not in serialized
    assert "user@example.com" not in serialized
    assert "9876543210" not in serialized
