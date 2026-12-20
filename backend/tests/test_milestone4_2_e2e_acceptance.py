"""Milestone 4.2 End-to-End Agentic Investigation Acceptance Tests (5 Canonical Scenarios)."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.auren_client import auren_recovery_client
from backend.app.services.auren_projector import project_auren_event
from backend.app.services.incident_service import IncidentService
from backend.app.services.model_gateway import ModelResponse, model_gateway
from backend.app.services.rag import RagIngestionService
from backend.app.services.reconciliation_engine import ReconciliationEngine
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _seed_runbooks_and_history(db: Session, run_id: str) -> None:
    ing = RagIngestionService(db, gateway=model_gateway)
    ing.ingest_runbooks_dir("docs/runbooks")

    # Seed one verified historical MISSING_ORDER resolution
    htxn = Transaction(
        id=f"txn_m42h_{run_id}",
        provider_transaction_id=f"pay_m42h_{run_id}",
        merchant_reference=f"ORD-M42H-{run_id}",
        amount=Decimal("1999.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(htxn)
    db.flush()
    hinc = Incident(
        id=f"inc_m42h_{run_id}",
        transaction_id=htxn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="RESOLVED",
        description="Historical MISSING_ORDER resolved via RECONSTRUCT_ORDER",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Order persistence dropped after capture."}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    hrec = Recovery(
        id=f"rec_m42h_{run_id}",
        incident_id=hinc.id,
        idempotency_key=f"idem_m42h_{run_id}",
        proposed_action="Reconstruct missing order",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        approval_status="APPROVED",
        execution_status="COMPLETED",
        verification_status="VERIFIED",
        execution_result="RECONSTRUCTED",
    )
    db.add_all([hinc, hrec])
    db.commit()
    ing.ingest_verified_incident(hinc.id)


def test_five_canonical_agentic_investigation_scenarios_and_safety(
    db_session: Session, monkeypatch
):
    is_pg = db_session.bind is not None and db_session.bind.dialect.name == "postgresql"
    run_id = uuid.uuid4().hex[:6]

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(
        model_gateway,
        "generate_structured",
        lambda *a, **kw: ModelResponse(available=False, provider=None, model=None, output=None, error="no_key"),
    )
    _seed_runbooks_and_history(db_session, run_id)

    # Enable STDIO MCP on PostgreSQL (SQLite in-memory cannot be opened by subprocess)
    monkeypatch.setattr(settings, "mcp_mode", "stdio" if is_pg else "disabled")

    # ------------------------------------------------------------------
    # Scenario 1: Kafka consumer lag (deployment_investigator NOT invoked)
    # ------------------------------------------------------------------
    t1 = Transaction(
        id=f"txn_s1_{run_id}",
        provider_transaction_id=f"pay_s1_{run_id}",
        merchant_reference=f"ORD-S1-{run_id}",
        amount=Decimal("2499.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(t1)
    db_session.flush()
    db_session.add(
        KafkaEvent(
            id=f"kfk_s1_{run_id}",
            topic="recon.transactions.events",
            consumer_group="recon-incident-investigation",
            event_id=f"evt_s1_{run_id}",
            correlation_id=t1.merchant_reference,
            transaction_id=t1.id,
            status="LAGGING",
            lag_count=120,
            timestamp=utc_now(),
        )
    )
    out1 = ReconciliationEngine(db_session).reconcile_transaction(t1)
    inc1, _ = IncidentService(db_session).create_or_get_unresolved(t1.id, out1.anomalies[0], out1.evidence)
    db_session.commit()

    rca1 = orchestrator.investigate(db_session, inc1)
    trace1 = [s["agent"] for s in json.loads(inc1.agent_trace_json or "[]")]
    assert "kafka_investigator" in trace1
    assert "deployment_investigator" not in trace1
    assert "kafka" in rca1["primary_hypothesis"].lower()
    assert rca1["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    assert len(rca1["knowledge_citations"]) >= 1
    rec1 = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc1.id))
    assert rec1 is not None and rec1.approval_status == "PENDING" and rec1.execution_status == "NOT_STARTED"

    # ------------------------------------------------------------------
    # Scenario 2: Missing order after successful payment -> full recovery
    # ------------------------------------------------------------------
    mref2 = f"AUR-S2-{run_id}"
    pay2 = f"pay_s2_{run_id}"
    items2 = [{"variant_id": "var_1", "quantity": 1, "unit_price_paise": 499900, "line_total_paise": 499900, "currency": "INR"}]
    res2 = project_auren_event(
        db_session,
        {
            "event_id": f"evt_s2_{run_id}",
            "event_type": "payment.succeeded",
            "schema_version": "1.0",
            "event_version": "1.0",
            "producer": "AUREN",
            "aggregate_id": pay2,
            "transaction_id": pay2,
            "merchant_reference": mref2,
            "correlation_id": f"corr_{mref2}",
            "occurred_at": utc_now().isoformat(),
            "currency": "INR",
            "amount_paise": 499900,
            "payload": {
                "source_system": "AUREN",
                "merchant_reference": mref2,
                "provider_transaction_id": pay2,
                "amount_paise": 499900,
                "currency": "INR",
                "items": items2,
            },
        },
        grace_seconds=0,
    )
    inc2 = db_session.get(Incident, res2["incidents"][0])
    rca2 = json.loads(inc2.rca_json or "{}")
    assert len(rca2.get("knowledge_citations", [])) >= 1
    rec2 = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc2.id))
    assert rec2.approval_status == "PENDING"

    monkeypatch.setattr(
        auren_recovery_client,
        "reconstruct_order",
        lambda *a, **kw: {"status": "RECONSTRUCTED", "order_id": f"ord_s2_{run_id}", "total_paise": 499900},
    )
    monkeypatch.setattr(
        auren_recovery_client,
        "verify_order",
        lambda *a, **kw: {"order_exists": True, "currency": "INR", "total_paise": 499900, "order_status": "CONFIRMED"},
    )
    ex = RecoveryExecutor(db_session)
    ex.approve(rec2, approver_identity="lead@recon.in")
    done2 = ex.execute(rec2, actor="ops@recon.in")
    assert done2.verification_status == "VERIFIED"
    db_session.refresh(inc2)
    assert inc2.status == "RESOLVED"

    # ------------------------------------------------------------------
    # Scenario 3: Payment state contradiction -> no auto recovery
    # ------------------------------------------------------------------
    mref3 = f"AUR-S3-{run_id}"
    pay3 = f"pay_s3_{run_id}"
    project_auren_event(
        db_session,
        {
            "event_id": f"evt_s3a_{run_id}",
            "event_type": "payment.succeeded",
            "schema_version": "1.0",
            "producer": "AUREN",
            "aggregate_id": pay3,
            "transaction_id": pay3,
            "merchant_reference": mref3,
            "correlation_id": mref3,
            "occurred_at": utc_now().isoformat(),
            "currency": "INR",
            "amount_paise": 150000,
            "payload": {"source_system": "AUREN", "merchant_reference": mref3, "provider_transaction_id": pay3, "amount_paise": 150000, "currency": "INR"},
        },
        grace_seconds=0,
    )
    res3 = project_auren_event(
        db_session,
        {
            "event_id": f"evt_s3b_{run_id}",
            "event_type": "payment.failed",
            "schema_version": "1.0",
            "producer": "AUREN",
            "aggregate_id": pay3,
            "transaction_id": pay3,
            "merchant_reference": mref3,
            "correlation_id": mref3,
            "occurred_at": utc_now().isoformat(),
            "currency": "INR",
            "amount_paise": 150000,
            "payload": {"source_system": "AUREN", "merchant_reference": mref3, "provider_transaction_id": pay3, "amount_paise": 150000, "currency": "INR"},
        },
        grace_seconds=0,
    )
    inc3 = db_session.get(Incident, res3["incident_id"])
    assert inc3.incident_type == "PAYMENT_STATE_CONTRADICTION"
    assert db_session.scalar(select(Recovery).where(Recovery.incident_id == inc3.id)) is None
    rca3 = json.loads(inc3.rca_json or "{}")
    assert "contradictory" in rca3.get("primary_hypothesis", "").lower()

    # ------------------------------------------------------------------
    # Scenario 4: Deployment regression causing checkout mismatch
    # ------------------------------------------------------------------
    t4 = Transaction(
        id=f"txn_s4_{run_id}",
        provider_transaction_id=f"pay_s4_{run_id}",
        merchant_reference=f"ORD-S4-{run_id}",
        amount=Decimal("1000.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    o4 = Order(
        id=f"ord_s4_{run_id}",
        merchant_reference=t4.merchant_reference,
        provider_transaction_id=t4.provider_transaction_id,
        amount=Decimal("950.00"),
        currency="INR",
        order_status="CONFIRMED",
        created_at=utc_now(),
    )
    db_session.add_all([t4, o4])
    db_session.flush()
    db_session.add_all(
        [
            DeploymentRecord(
                id=f"dep_s4_{run_id}",
                service_name="checkout-api",
                version="v2.19.0",
                commit_sha="deadbeef",
                status="DEGRADED",
                notes="GST rounding regression in checkout-api",
                deployed_at=utc_now(),
            ),
            ApplicationLog(
                id=f"log_s4_{run_id}",
                service_name="checkout-api",
                level="ERROR",
                message="GST rounding regression detected during order total calculation",
                transaction_id=t4.id,
                correlation_id=t4.merchant_reference,
                timestamp=utc_now(),
            ),
        ]
    )
    out4 = ReconciliationEngine(db_session).reconcile_transaction(t4)
    inc4, _ = IncidentService(db_session).create_or_get_unresolved(t4.id, out4.anomalies[0], out4.evidence)
    db_session.commit()
    rca4 = orchestrator.investigate(db_session, inc4)
    trace4 = [s["agent"] for s in json.loads(inc4.agent_trace_json or "[]")]
    assert "deployment_investigator" in trace4
    assert "checkout-api" in rca4["primary_hypothesis"]

    # ------------------------------------------------------------------
    # Scenario 5: Database/order currency consistency failure (blocks recovery)
    # ------------------------------------------------------------------
    t5 = Transaction(
        id=f"txn_s5_{run_id}",
        provider_transaction_id=f"pay_s5_{run_id}",
        merchant_reference=f"ORD-S5-{run_id}",
        amount=Decimal("1000.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    o5 = Order(
        id=f"ord_s5_{run_id}",
        merchant_reference=t5.merchant_reference,
        provider_transaction_id=t5.provider_transaction_id,
        amount=Decimal("1000.00"),
        currency="USD",
        order_status="CONFIRMED",
        created_at=utc_now(),
    )
    db_session.add_all([t5, o5])
    db_session.flush()
    out5 = ReconciliationEngine(db_session).reconcile_transaction(t5)
    inc5, _ = IncidentService(db_session).create_or_get_unresolved(t5.id, out5.anomalies[0], out5.evidence)
    db_session.commit()
    orchestrator.investigate(db_session, inc5)
    rec5 = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc5.id))
    assert rec5 is not None and rec5.approval_status == "PENDING"
    # Verify REFUNDED payment cannot be recovered
    ex.approve(rec5, approver_identity="lead@recon.in")
    t5.payment_status = "REFUNDED"
    db_session.commit()
    with pytest.raises(RecoveryError) as exc_ref:
        ex.execute(rec5, actor="ops@recon.in")
    assert exc_ref.value.status_code == 409
