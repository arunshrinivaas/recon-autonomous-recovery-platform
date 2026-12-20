import asyncio
import json
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from google.adk.agents import Agent
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from backend.app.agents.orchestrator import (
    ExplainableRCASchema,
    InvestigationOrchestrator,
    database_investigator_adk,
    deployment_investigator_adk,
    kafka_investigator_adk,
    log_investigator_adk,
    rca_planner_adk,
    root_orchestrator_adk,
)
from backend.app.database import Base, utc_now
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import GatewayConfig, ModelGateway
from backend.app.services.outbox_service import OutboxService
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


# --- STEP 2: ADK Agent Validation ---


def test_adk_agents_registered_and_dynamically_selected(db_session):
    assert isinstance(root_orchestrator_adk, Agent)
    sub_names = {a.name for a in root_orchestrator_adk.sub_agents}
    expected = {
        log_investigator_adk.name,
        database_investigator_adk.name,
        kafka_investigator_adk.name,
        deployment_investigator_adk.name,
        rca_planner_adk.name,
    }
    assert sub_names == expected
    for agent in root_orchestrator_adk.sub_agents:
        assert agent.instruction and len(agent.instruction) > 10

    orch = InvestigationOrchestrator()
    # Dynamic selection: CURRENCY_MISMATCH should NOT invoke all 5
    assert orch.select_specialists("CURRENCY_MISMATCH") == ["database_investigator"]
    assert len(orch.select_specialists("MISSING_ORDER")) == 4

    # Real investigation execution & persistence
    now = utc_now()
    txn = Transaction(
        id="txn_adk_1",
        provider_transaction_id="ch_adk_1",
        merchant_reference="TXN-ADK-1",
        amount=Decimal("100.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    inc = Incident(
        id="inc_adk_1",
        transaction_id="txn_adk_1",
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="OPEN",
        description="Missing order",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    db_session.add_all([txn, inc])
    db_session.commit()

    rca = orch.investigate(db_session, inc)
    assert rca["confidence_evidence_strength"] in ("HIGH", "MEDIUM", "LOW")
    assert inc.rca_json is not None
    trace = json.loads(inc.agent_trace_json or "[]")
    assert 3 <= len(trace) <= 5


# --- STEP 3: Continuous Monitoring & Stale Event Recovery ---


def test_outbox_atomic_ingest_and_stale_worker_recovery(db_session):
    outbox = OutboxService(db_session)
    txn, evt, is_new = outbox.ingest_transaction(
        txn_id="txn_stale_1",
        provider_transaction_id="ch_stale_1",
        merchant_reference="TXN-STALE-1",
        amount=Decimal("310.00"),
        currency="USD",
        payment_status="SUCCEEDED",
    )
    assert is_new is True
    assert evt.status == "PENDING"

    # Simulate worker crash after claiming event 120 seconds ago
    evt.status = "CLAIMED"
    evt.claimed_by = "crashed-worker"
    evt.claimed_at = utc_now() - timedelta(seconds=120)
    db_session.commit()

    # New worker reclaims stale event
    reclaimed = outbox.claim_pending_events(worker_id="recovered-worker", stale_seconds=60)
    assert len(reclaimed) == 1
    assert reclaimed[0].id == evt.id

    res = outbox.process_event(reclaimed[0], orchestrator=InvestigationOrchestrator())
    assert res["status"] == "processed"
    assert res["incidents_created"] == 1


def test_background_worker_processes_outbox_autonomously(tmp_path: Path):
    db_file = tmp_path / "worker_test.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    LocalSession = sessionmaker(bind=eng, autoflush=False, autocommit=False)

    with LocalSession() as db:
        OutboxService(db).ingest_transaction(
            txn_id="txn_bg_1",
            provider_transaction_id="ch_bg_1",
            merchant_reference="TXN-BG-1",
            amount=Decimal("55.00"),
            currency="USD",
            payment_status="SUCCEEDED",
        )

    async def run_worker_once():
        with LocalSession() as db:
            outbox = OutboxService(db)
            processed = outbox.process_pending_batch(
                worker_id="async-test", orchestrator=InvestigationOrchestrator()
            )
            assert processed == 1

    asyncio.run(run_worker_once())

    # Simulate database restart (new engine & session)
    eng.dispose()
    eng2 = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    LocalSession2 = sessionmaker(bind=eng2, autoflush=False, autocommit=False)
    with LocalSession2() as db:
        evt = db.scalar(select(OutboxEvent).where(OutboxEvent.aggregate_id == "txn_bg_1"))
        inc = db.scalar(select(Incident).where(Incident.transaction_id == "txn_bg_1"))
        assert evt is not None and evt.status == "PROCESSED"
        assert inc is not None and inc.status == "AWAITING_APPROVAL"
    eng2.dispose()


# --- STEP 4 & 8: Recovery Safety, Expiration, Refund Guard, Partial/Failed Verification ---


def test_recovery_safety_guards_and_failure_states(db_session):
    now = utc_now()
    # 1. Expired approval
    txn1 = Transaction(
        id="txn_exp",
        provider_transaction_id="ch_exp",
        merchant_reference="TXN-EXP",
        amount=Decimal("100.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    inc1 = Incident(
        id="inc_exp",
        transaction_id="txn_exp",
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Missing",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    rec1 = Recovery(
        id="rec_exp",
        incident_id="inc_exp",
        idempotency_key="idem_exp",
        proposed_action="Reconstruct",
        operation_type="RECONSTRUCT_ORDER",
        approval_status="APPROVED",
        approver_identity="op@recon.local",
        approved_at=now - timedelta(hours=2),
        approval_expires_at=now - timedelta(hours=1),
    )
    db_session.add_all([txn1, inc1, rec1])
    db_session.commit()

    executor = RecoveryExecutor(db_session)
    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec1, actor="op@recon.local")
    assert exc.value.status_code == 403

    # 2. Rejected approval cannot execute
    rec1.approval_status = "PENDING"
    rec1.approval_expires_at = None
    db_session.commit()
    executor.reject(rec1, approver_identity="op@recon.local", reason="False positive")
    assert inc1.status == "REJECTED"
    with pytest.raises(RecoveryError) as exc_rej:
        executor.execute(rec1, actor="op@recon.local")
    assert exc_rej.value.status_code == 403

    # 3. Refunded payment protection
    txn_ref = Transaction(
        id="txn_ref",
        provider_transaction_id="ch_ref",
        merchant_reference="TXN-REF",
        amount=Decimal("80.00"),
        currency="USD",
        payment_status="REFUNDED",
        created_at=now,
        updated_at=now,
    )
    inc_ref = Incident(
        id="inc_ref",
        transaction_id="txn_ref",
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Refunded",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    rec_ref = Recovery(
        id="rec_ref",
        incident_id="inc_ref",
        idempotency_key="idem_ref",
        proposed_action="Reconstruct",
        operation_type="RECONSTRUCT_ORDER",
        approval_status="APPROVED",
        approver_identity="op@recon.local",
        approved_at=now,
        approval_expires_at=now + timedelta(minutes=30),
    )
    db_session.add_all([txn_ref, inc_ref, rec_ref])
    db_session.commit()

    with pytest.raises(RecoveryError) as exc_refund:
        executor.execute(rec_ref, actor="op@recon.local")
    assert exc_refund.value.status_code == 409

    # 4. Partial verification (order exists & matches, but Kafka event lagging)
    txn_part = Transaction(
        id="txn_part",
        provider_transaction_id="ch_part",
        merchant_reference="TXN-PART",
        amount=Decimal("40.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    ord_part = Order(
        id="ord_part",
        merchant_reference="TXN-PART",
        provider_transaction_id="ch_part",
        amount=Decimal("40.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    kfk_part = KafkaEvent(
        id="kfk_part",
        topic="order.created",
        consumer_group="fulfillment",
        event_id="evt_part",
        transaction_id="txn_part",
        status="LAGGING",
        lag_count=5,
        timestamp=now,
    )
    inc_part = Incident(
        id="inc_part",
        transaction_id="txn_part",
        incident_type="UNKNOWN_STATE",
        severity="MEDIUM",
        status="AWAITING_APPROVAL",
        description="Lag",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    rec_part = Recovery(
        id="rec_part",
        incident_id="inc_part",
        idempotency_key="idem_part",
        proposed_action="Verify",
        operation_type="RECONCILE_RECORD",
        execution_status="COMPLETED",
    )
    db_session.add_all([txn_part, ord_part, kfk_part, inc_part, rec_part])
    db_session.commit()

    verified = executor.verify(rec_part, actor="verifier")
    assert verified.verification_status == "PARTIALLY_VERIFIED"


# --- STEP 5: Model Gateway Validation (Retries, Fallback, Invalid JSON, Circuit Breaker) ---


def test_model_gateway_retries_fallback_invalid_output_and_circuit_breaker():
    cfg = GatewayConfig(
        max_retries=1,
        base_backoff_seconds=0.01,
        circuit_failure_threshold=2,
        circuit_reset_seconds=0.05,
    )
    gw = ModelGateway(config=cfg)

    valid_json = ExplainableRCASchema(
        primary_hypothesis="Lock timeout",
        supporting_evidence=["Log error"],
        contradicting_evidence=[],
        alternative_hypotheses=[],
        confidence_evidence_strength="HIGH",
        affected_services=["orders-service"],
        business_impact="1 order delayed",
        affected_transaction_count=1,
        missing_evidence=[],
        recommended_recovery="Reconstruct order",
        verification_criteria=["Order exists"],
        facts_vs_hypotheses={"verified_facts": ["Log error"], "hypotheses": ["Lock timeout"]},
    ).model_dump_json()

    with patch("backend.app.services.model_gateway.settings.llm_primary_provider", "gemini"), patch.object(
        gw, "_get_api_key", return_value="test-key-not-real"
    ):
        # 1. Primary timeout/rate-limit -> fallback succeeds
        with patch.object(
            gw,
            "_invoke_google_genai",
            side_effect=[TimeoutError("timeout"), TimeoutError("rate limit"), valid_json],
        ):
            res = gw.generate_structured("prompt", ExplainableRCASchema)
            assert res.available is True
            assert res.model == cfg.fallback_model

        # 2. Invalid structured output -> all fail -> circuit opens after threshold=2
        with patch.object(gw, "_invoke_google_genai", return_value="not-json"):
            r1 = gw.generate_structured("prompt", ExplainableRCASchema)
            assert r1.available is False
            assert gw.circuit.state == "CLOSED"

            r2 = gw.generate_structured("prompt", ExplainableRCASchema)
            assert r2.available is False
            assert gw.circuit.state == "OPEN"

            # While OPEN, requests are short-circuited
            r3 = gw.generate_structured("prompt", ExplainableRCASchema)
            assert r3.available is False
            assert "circuit breaker is OPEN" in (r3.error or "")

        # 3. Wait for reset -> HALF_OPEN -> success closes circuit
        time.sleep(0.06)
        assert gw.circuit.state == "HALF_OPEN"
        with patch.object(gw, "_invoke_google_genai", return_value=valid_json):
            r4 = gw.generate_structured("prompt", ExplainableRCASchema)
            assert r4.available is True
            assert gw.circuit.state == "CLOSED"
