"""Milestone 4.5 integration tests: production ADK Runner, dynamic delegation, MCP, RAG, resilience, and safety."""

import json
import json as json_lib
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.agents.orchestrator import orchestrator
from backend.app.config import settings
from backend.app.database import Base, utc_now
from backend.app.models.incident import Incident
from backend.app.models.indian_commerce import RefundRecord
from backend.app.models.order import Order
from backend.app.models.rag import RagChunk, RagDocument
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.incident_service import IncidentService
from backend.app.services.model_gateway import model_gateway
from backend.app.services.reconciliation_engine import ReconciliationEngine
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


@pytest.fixture
def isolated_db(tmp_path):
    db_file = tmp_path / "m45_test.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with SessionLocal() as db:
        yield db, f"sqlite:///{db_file}"


@pytest.fixture(autouse=True)
def _reset_gateway_state():
    model_gateway.provider_cooldowns.clear()
    model_gateway.circuit.failures = 0
    model_gateway.circuit.opened_at = None
    for cb in model_gateway.provider_circuits.values():
        cb.failures = 0
        cb.opened_at = None
    yield
    model_gateway.provider_cooldowns.clear()
    model_gateway.circuit.failures = 0
    model_gateway.circuit.opened_at = None
    for cb in model_gateway.provider_circuits.values():
        cb.failures = 0
        cb.opened_at = None


def _seed_rag_runbook(db: Session) -> str:
    doc = RagDocument(
        id="doc_rb_m45_missing",
        source_type="RUNBOOK",
        source_id="docs/runbooks/missing_order.md",
        version=1,
        doc_version="v1.0",
        status="ACTIVE",
        title="Missing Order After Captured Payment",
        source_path="docs/runbooks/missing_order.md",
        content_hash="hash_m45_1",
        metadata_json=json.dumps({"incident_type": "MISSING_ORDER", "service_name": "orders-service"}),
        is_synthetic=False,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    chunk_id = "chk_m45_missing_1"
    chunk = RagChunk(
        id=chunk_id,
        document_id=doc.id,
        chunk_index=0,
        section_heading="Safe Order Reconstruction",
        heading_path="Missing Order > Safe Order Reconstruction",
        content="Verify payment capture status and reconstruct order idempotently. Never refund automatically.",
        content_hash="chash_m45_1",
        metadata_json=json.dumps({"incident_type": "MISSING_ORDER", "service_name": "orders-service"}),
        embedding_model="gemini-embedding-001",
        embedding_version="1",
        created_at=utc_now(),
    )
    db.add_all([doc, chunk])
    db.commit()
    return chunk_id


def _seed_missing_order_incident(db: Session) -> tuple[Transaction, Incident]:
    now = utc_now()
    txn = Transaction(
        id=f"txn_{uuid.uuid4().hex[:10]}",
        provider_transaction_id=f"pay_{uuid.uuid4().hex[:8]}",
        merchant_reference=f"ORD-M45-{uuid.uuid4().hex[:6]}",
        correlation_id=f"corr_{uuid.uuid4().hex[:8]}",
        amount=Decimal("1499.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        payment_method="UPI",
        is_synthetic=True,
        created_at=now - timedelta(minutes=2),
        updated_at=now - timedelta(minutes=2),
    )
    db.add(txn)
    db.flush()
    db.add(
        ApplicationLog(
            id=f"log_{uuid.uuid4().hex[:10]}",
            transaction_id=txn.id,
            correlation_id=txn.correlation_id,
            service_name="orders-service",
            level="ERROR",
            message="Order persistence failed due to database connection pool timeout.",
            timestamp=now - timedelta(minutes=1),
        )
    )
    db.add(
        KafkaEvent(
            id=f"kfk_{uuid.uuid4().hex[:10]}",
            event_id=f"evt_{uuid.uuid4().hex[:10]}",
            transaction_id=txn.id,
            correlation_id=txn.merchant_reference,
            topic="recon.orders.events",
            consumer_group="orders-persister",
            status="FAILED",
            lag_count=0,
            error_detail="Order write skipped after pool timeout",
            timestamp=now - timedelta(minutes=1),
        )
    )
    db.commit()

    outcome = ReconciliationEngine(db).reconcile_transaction(txn)
    assert outcome.anomalies, "Expected MISSING_ORDER anomaly"
    inc, _ = IncidentService(db).create_or_get_unresolved(
        txn.id, outcome.anomalies[0], outcome.evidence
    )
    db.commit()
    return txn, inc


def test_adk_runner_dynamic_delegation_tools_rag_and_citation_guard(isolated_db, monkeypatch):
    db, _ = isolated_db
    valid_chunk_id = _seed_rag_runbook(db)
    txn, inc = _seed_missing_order_incident(db)

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setenv("RECON_LLM_MIN_REQUEST_INTERVAL_SECONDS", "0")
    monkeypatch.setattr(settings, "llm_routing_enabled", True)
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "mcp_mode", "disabled")

    turn = {"n": 0}

    async def _mock_post(self, url, json=None, headers=None, **kwargs):
        turn["n"] += 1
        n = turn["n"]
        req = httpx.Request("POST", url)
        # Turn 1: root orchestrator delegates to database_investigator
        if n == 1:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{
                                "id": "call_t1",
                                "type": "function",
                                "function": {
                                    "name": "transfer_to_agent",
                                    "arguments": '{"agent_name": "database_investigator"}',
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
                },
            )
        # Turn 2: database_investigator calls inspect_database_consistency
        if n == 2:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{
                                "id": "call_db1",
                                "type": "function",
                                "function": {
                                    "name": "tool_inspect_database_consistency",
                                    "arguments": f'{{"transaction_id": "{txn.id}"}}',
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 60, "completion_tokens": 12, "total_tokens": 72},
                },
            )
        # Turn 3: database_investigator transfers to rca_recovery_planner
        if n == 3:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{
                                "id": "call_t2",
                                "type": "function",
                                "function": {
                                    "name": "transfer_to_agent",
                                    "arguments": '{"agent_name": "rca_recovery_planner"}',
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 10, "total_tokens": 80},
                },
            )
        # Turn 4: rca_recovery_planner calls retrieve_operational_knowledge
        if n == 4:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{
                                "id": "call_rag1",
                                "type": "function",
                                "function": {
                                    "name": "tool_retrieve_operational_knowledge",
                                    "arguments": '{"query": "reconstruct order", "incident_type": "MISSING_ORDER"}',
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 15, "total_tokens": 95},
                },
            )
        # Turn 5: rca_recovery_planner emits final ExplainableRCASchema JSON (with one fabricated citation to test stripping)
        rca_payload = {
            "primary_hypothesis": "Order persistence failed after payment capture due to pool timeout.",
            "supporting_evidence": [f"Payment {txn.merchant_reference} SUCCEEDED for 1499.00 INR", "0 orders persisted"],
            "contradicting_evidence": [],
            "alternative_hypotheses": ["Transient DB lock"],
            "contributing_factors": ["Connection pool timeout"],
            "secondary_symptoms": [],
            "correlated_unrelated_anomalies": [],
            "confidence_evidence_strength": "HIGH",
            "affected_services": ["orders-service"],
            "business_impact": f"Order missing for {txn.merchant_reference}",
            "affected_transaction_count": 1,
            "missing_evidence": [],
            "recommended_recovery": "Reconstruct missing order record idempotently.",
            "verification_criteria": ["Order exists with matching INR amount"],
            "facts_vs_hypotheses": {"verified_facts": ["Payment SUCCEEDED"], "hypotheses": ["DB pool timeout"]},
            "knowledge_citations": [
                {"chunk_id": valid_chunk_id, "title": "Missing Order After Captured Payment"},
                {"chunk_id": "chk_fabricated_999", "title": "Fabricated Citation"},
            ],
        }
        return httpx.Response(
            200,
            request=req,
            json={
                "choices": [{"message": {"role": "assistant", "content": json_lib.dumps(rca_payload)}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_post)

    rca = orchestrator.investigate(db, inc)
    ev = json.loads(inc.evidence_json)
    mt = ev["model_telemetry"]

    assert mt["adk_runner"] is True, mt
    assert mt["provider"] == "openrouter", mt
    assert mt["provenance"] == "LIVE_AI_INVESTIGATION"
    assert mt["fallback_status"] == "PRIMARY_ONLY"
    assert mt["specialists_delegated"] == ["database_investigator", "rca_recovery_planner"]
    tool_names = [t["tool"] for t in mt["tool_calls"]]
    assert "inspect_database_consistency" in tool_names
    assert "retrieve_operational_knowledge" in tool_names
    assert mt["token_usage"]["total_tokens"] == 507
    assert rca["analysis_mode"] == "LIVE_AI_INVESTIGATION"
    cited_ids = [c["chunk_id"] for c in rca["knowledge_citations"]]
    assert cited_ids == [valid_chunk_id]


def test_adk_resilience_401_429_timeout_and_budget_fallback(isolated_db, monkeypatch):
    db, _ = isolated_db
    _, inc = _seed_missing_order_incident(db)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setenv("RECON_LLM_MIN_REQUEST_INTERVAL_SECONDS", "0")
    monkeypatch.setattr(settings, "llm_routing_enabled", True)
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "mcp_mode", "disabled")

    # 1. HTTP 401 -> no repeated retries, sets cooldown, deterministic fallback
    calls = {"n": 0}

    async def _mock_401(self, url, json=None, headers=None, **kwargs):
        calls["n"] += 1
        return httpx.Response(401, request=httpx.Request("POST", url), json={"error": "invalid"})

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_401)
    rca = orchestrator.investigate(db, inc)
    assert calls["n"] == 1
    assert rca["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    assert model_gateway._in_cooldown("openrouter")

    # 2. HTTP 429 -> respects Retry-After with single bounded retry, then sets cooldown + fallback
    model_gateway.provider_cooldowns.clear()
    calls["n"] = 0
    sleep_calls = []

    async def _fast_sleep(sec):
        sleep_calls.append(sec)

    import asyncio as _asyncio
    monkeypatch.setattr(_asyncio, "sleep", _fast_sleep)

    async def _mock_429(self, url, json=None, headers=None, **kwargs):
        calls["n"] += 1
        return httpx.Response(429, request=httpx.Request("POST", url), headers={"Retry-After": "4"})

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_429)
    rca = orchestrator.investigate(db, inc)
    assert calls["n"] == 2
    assert sleep_calls == [4.0]
    assert rca["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    assert model_gateway._in_cooldown("openrouter")

    # 3. Timeout -> bounded retries (max_retries_per_provider=1 => 2 calls) + fallback
    model_gateway.provider_cooldowns.clear()
    calls["n"] = 0

    async def _mock_timeout(self, url, json=None, headers=None, **kwargs):
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_timeout)
    rca = orchestrator.investigate(db, inc)
    assert calls["n"] == 2
    assert rca["analysis_mode"] == "DETERMINISTIC_FALLBACK"

    # 4. Budget exhaustion -> stops at max_requests_per_investigation
    model_gateway.provider_cooldowns.clear()
    model_gateway.provider_circuits["openrouter"].failures = 0
    model_gateway.provider_circuits["openrouter"].opened_at = None
    monkeypatch.setattr(model_gateway.config, "max_requests_per_investigation", 2)
    calls["n"] = 0

    async def _mock_looping_tool(self, url, json=None, headers=None, **kwargs):
        calls["n"] += 1
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "tool_calls": [{
                            "id": f"call_{calls['n']}",
                            "type": "function",
                            "function": {"name": "transfer_to_agent", "arguments": '{"agent_name": "log_investigator"}'},
                        }],
                    }
                }]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_looping_tool)
    rca = orchestrator.investigate(db, inc)
    assert calls["n"] == 2
    assert rca["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    ev = json.loads(inc.evidence_json)
    assert ev["model_telemetry"]["requests_used"] == 2
    monkeypatch.setattr(model_gateway.config, "max_requests_per_investigation", 8)


def test_recovery_safety_controls_remain_enforced(isolated_db, monkeypatch):
    db, _ = isolated_db
    monkeypatch.setattr(settings, "llm_routing_enabled", False)
    now = utc_now()

    # A. Payment contradiction -> stays INVESTIGATING, no recovery created
    txn_c = Transaction(
        id="txn_m45_contra",
        provider_transaction_id="pay_m45_contra",
        merchant_reference="ORD-M45-CONTRA",
        amount=Decimal("500.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        payment_method="UPI",
        created_at=now,
        updated_at=now,
    )
    inc_c = Incident(
        id="inc_m45_contra",
        transaction_id=txn_c.id,
        incident_type="PAYMENT_STATE_CONTRADICTION",
        severity="CRITICAL",
        status="OPEN",
        description="Conflicting SUCCEEDED and FAILED events.",
        evidence_json=json.dumps({
            "requires_reconciliation": True,
            "trusted_payment_status": "SUCCEEDED",
            "contradictory_events": [{"event_id": "e1", "payment_status": "SUCCEEDED"}, {"event_id": "e2", "payment_status": "FAILED"}],
        }),
        detected_at=now,
        updated_at=now,
    )
    db.add_all([txn_c, inc_c])
    db.commit()
    orchestrator.investigate(db, inc_c)
    assert inc_c.status == "INVESTIGATING"
    assert db.scalar(select(Recovery).where(Recovery.incident_id == inc_c.id)) is None

    # B. Currency mismatch -> blocks execution even if approved
    txn_cur = Transaction(
        id="txn_m45_cur",
        provider_transaction_id="pay_m45_cur",
        merchant_reference="ORD-M45-CUR",
        amount=Decimal("1000.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        payment_method="UPI",
        created_at=now,
        updated_at=now,
    )
    ord_cur = Order(
        id="ord_m45_cur",
        merchant_reference="ORD-M45-CUR",
        provider_transaction_id="pay_m45_cur",
        amount=Decimal("1000.00"),
        currency="USD",
        order_status="CREATED",
        created_at=now,
    )
    inc_cur = Incident(
        id="inc_m45_cur",
        transaction_id=txn_cur.id,
        incident_type="CURRENCY_MISMATCH",
        severity="HIGH",
        status="OPEN",
        description="INR vs USD currency mismatch",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    db.add_all([txn_cur, ord_cur, inc_cur])
    db.commit()
    orchestrator.investigate(db, inc_cur)
    rec_cur = db.scalar(select(Recovery).where(Recovery.incident_id == inc_cur.id))
    assert rec_cur is not None
    executor = RecoveryExecutor(db)
    # Cannot execute without approval
    with pytest.raises(RecoveryError, match="approval"):
        executor.execute(rec_cur, actor="op@recon.io")
    # Even after approval, currency mismatch blocks financial/order recovery
    rec_cur.operation_type = "RECONSTRUCT_ORDER"
    from backend.app.services.evidence_freshness import compute_evidence_version
    ev_cur = json.loads(inc_cur.evidence_json or "{}")
    ev_cur["evidence_version"] = compute_evidence_version(db, txn_cur, inc_cur, recovery=rec_cur)
    inc_cur.evidence_json = json.dumps(ev_cur)
    db.commit()
    executor.approve(rec_cur, approver_identity="admin@recon.io")
    with pytest.raises(RecoveryError, match="[Cc]urrency"):
        executor.execute(rec_cur, actor="admin@recon.io")

    # C. Missing order -> proposes RECONSTRUCT_ORDER (not refund) and requires approval
    _, inc_m = _seed_missing_order_incident(db)
    orchestrator.investigate(db, inc_m)
    rec_m = db.scalar(select(Recovery).where(Recovery.incident_id == inc_m.id))
    assert rec_m is not None
    assert rec_m.operation_type == "RECONSTRUCT_ORDER"
    assert rec_m.approval_status == "PENDING"


def test_concurrent_adk_investigations_pacing_and_partial_evidence_preservation(tmp_path, monkeypatch):
    import concurrent.futures
    import time

    db_file = tmp_path / "m45_1_concurrent.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SessionLocal() as db:
        _, inc1 = _seed_missing_order_incident(db)
        _, inc2 = _seed_missing_order_incident(db)
        inc1_id, inc2_id = inc1.id, inc2.id

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setenv("RECON_LLM_MIN_REQUEST_INTERVAL_SECONDS", "0.25")
    monkeypatch.setattr(settings, "llm_routing_enabled", True)
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "mcp_mode", "disabled")
    monkeypatch.setattr(model_gateway.config, "max_retries_per_provider", 0)

    call_times: list[float] = []

    async def _mock_partial_then_429(self, url, json=None, headers=None, **kwargs):
        call_times.append(time.monotonic())
        req = httpx.Request("POST", url)
        msgs = (json or {}).get("messages") or []
        if len(msgs) <= 2:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{
                                "id": f"call_{len(call_times)}",
                                "type": "function",
                                "function": {"name": "transfer_to_agent", "arguments": '{"agent_name": "database_investigator"}'},
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
                },
            )
        return httpx.Response(429, request=req, headers={"Retry-After": "2"})

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_partial_then_429)

    def _run_one(iid: str) -> dict:
        with SessionLocal() as sdb:
            inc = sdb.get(Incident, iid)
            rca = orchestrator.investigate(sdb, inc)
            return {
                "rca_mode": rca["analysis_mode"],
                "ev": json.loads(inc.evidence_json),
                "trace": json.loads(inc.agent_trace_json),
            }

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        r1, r2 = list(pool.map(_run_one, [inc1_id, inc2_id]))

    # Both completed safely without corruption or claiming live AI
    assert r1["rca_mode"] == "DETERMINISTIC_FALLBACK"
    assert r2["rca_mode"] == "DETERMINISTIC_FALLBACK"
    # At least one ran partial ADK delegation and preserved partial_ai_execution telemetry
    assert any(r["ev"]["model_telemetry"]["partial_ai_execution"] is True for r in (r1, r2))
    assert any(t.get("status") == "partial" for r in (r1, r2) for t in r["trace"])
    # Pacing enforced minimum interval between concurrent requests
    call_times.sort()
    if len(call_times) >= 2:
        assert (call_times[1] - call_times[0]) >= 0.20

