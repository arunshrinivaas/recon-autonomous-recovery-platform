"""Milestone 3.3 Regression Tests: Google ADK + Hybrid RAG Integration."""

import json
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import ExplainableRCASchema, orchestrator, rca_planner_adk
from backend.app.agents.tools import retrieve_operational_knowledge
from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import ModelResponse, model_gateway
from backend.app.services.rag import RagIngestionService


def _vec(axis: int, dims: int = 768) -> list[float]:
    v = [0.0] * dims
    v[axis % dims] = 1.0
    return v


def test_adk_tool_registration():
    assert retrieve_operational_knowledge in rca_planner_adk.tools
    assert rca_planner_adk.name == "rca_recovery_planner"


def test_orchestrator_rag_investigation_citations_safety_and_fallbacks(db_session: Session, monkeypatch):
    is_pg = db_session.bind is not None and db_session.bind.dialect.name == "postgresql"
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKeyM33")
    monkeypatch.setattr(
        model_gateway,
        "_invoke_google_embeddings",
        lambda *, api_key, model_name, texts, dimensions, task_type: [_vec(0, dimensions) for _ in texts],
    )

    # Seed 1 verified historical incident + 1 active runbook
    ing = RagIngestionService(db_session, gateway=model_gateway)
    ing.ingest_runbook(
        source_id="rb_missing_order",
        title="Missing Order Playbook",
        markdown_text="# Missing Order Playbook\n\n## Recovery\nReconstruct MISSING_ORDER only after payment SUCCEEDED.\n",
        service_tags=["orders"],
    )

    run_id = uuid.uuid4().hex[:6]
    hist_txn = Transaction(
        id=f"txn_hist_{run_id}",
        provider_transaction_id=f"pay_hist_{run_id}",
        merchant_reference=f"ORD-HIST-{run_id}",
        amount=Decimal("1500.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(hist_txn)
    db_session.flush()
    hist_inc = Incident(
        id=f"inc_hist_{run_id}",
        transaction_id=hist_txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="RESOLVED",
        description="MISSING_ORDER resolved via RECONSTRUCT_ORDER",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Order persistence dropped after capture."}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    hist_rec = Recovery(
        id=f"rec_hist_{run_id}",
        incident_id=hist_inc.id,
        idempotency_key=f"idem_hist_{run_id}",
        proposed_action="Reconstruct missing order",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        approval_status="APPROVED",
        execution_status="COMPLETED",
        verification_status="VERIFIED",
        execution_result="RECONSTRUCTED",
    )
    db_session.add_all([hist_inc, hist_rec])
    db_session.commit()
    ing.ingest_verified_incident(hist_inc.id)

    # Create a new MISSING_ORDER incident to investigate
    cur_txn = Transaction(
        id=f"txn_cur_{run_id}",
        provider_transaction_id=f"pay_cur_{run_id}",
        merchant_reference=f"ORD-CUR-{run_id}",
        amount=Decimal("4999.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(cur_txn)
    db_session.flush()
    cur_inc = Incident(
        id=f"inc_cur_{run_id}",
        transaction_id=cur_txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="OPEN",
        description="Payment succeeded but MISSING_ORDER detected",
        evidence_json=json.dumps({"auren_envelope": {"event_id": "evt_keep_me"}}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(cur_inc)
    db_session.commit()

    # 1. Deterministic investigation with RAG (no live LLM key -> DETERMINISTIC_FALLBACK)
    monkeypatch.setattr(
        model_gateway,
        "generate_structured",
        lambda *a, **kw: ModelResponse(available=False, provider=None, model=None, output=None, error="disabled"),
    )
    rca = orchestrator.investigate(db_session, cur_inc)
    assert rca["retrieval_mode"] == ("HYBRID" if is_pg else "KEYWORD_ONLY")
    assert len(rca["historical_incidents"]) >= 1
    assert len(rca["runbook_references"]) >= 1
    assert len(rca["knowledge_citations"]) >= 2
    assert rca["recommendation_confidence"] in ("HIGH", "MEDIUM", "LOW")

    # Evidence preserved (auren_envelope not overwritten) & rag_retrieval telemetry recorded
    ev = json.loads(cur_inc.evidence_json)
    assert ev["auren_envelope"]["event_id"] == "evt_keep_me"
    assert ev["rag_retrieval"]["retrieval_mode"] == rca["retrieval_mode"]

    # Dynamic specialist selection preserved (deployment_investigator not invoked without deploy logs)
    trace = json.loads(cur_inc.agent_trace_json or "[]")
    assert "deployment_investigator" not in [t["agent"] for t in trace]

    # Recovery remains strictly PENDING / NOT_STARTED (RAG never executes recovery)
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == cur_inc.id))
    assert rec is not None
    assert rec.approval_status == "PENDING"
    assert rec.execution_status == "NOT_STARTED"

    # 2. Anti-fabrication citation guard when LLM returns a fake chunk_id
    real_cid = rca["knowledge_citations"][0]["chunk_id"]

    def _mock_llm(prompt, schema):
        obj = ExplainableRCASchema(
            primary_hypothesis="Order persistence dropped.",
            supporting_evidence=["Payment SUCCEEDED"],
            contradicting_evidence=[],
            alternative_hypotheses=[],
            confidence_evidence_strength="HIGH",
            affected_services=["orders"],
            business_impact="Missing order",
            affected_transaction_count=1,
            missing_evidence=[],
            recommended_recovery="Reconstruct order",
            verification_criteria=["Order exists"],
            facts_vs_hypotheses={"verified_facts": ["Payment SUCCEEDED"], "hypotheses": ["Order dropped"]},
            knowledge_citations=[
                {"chunk_id": "fake_chunk_999", "title": "Hallucinated"},
                {"chunk_id": real_cid, "title": "Real"},
            ],
        )
        return ModelResponse(available=True, provider="google-gemini", model="gemini-2.5-flash", output=obj)

    monkeypatch.setattr(model_gateway, "generate_structured", _mock_llm)
    rca_ai = orchestrator.investigate(db_session, cur_inc)
    assert [c["chunk_id"] for c in rca_ai["knowledge_citations"]] == [real_cid]

    # 3. Fully unavailable retrieval -> graceful UNAVAILABLE + knowledge_gaps + deterministic RCA
    monkeypatch.setattr(
        model_gateway,
        "generate_structured",
        lambda *a, **kw: ModelResponse(available=False, provider=None, model=None, output=None, error="disabled"),
    )
    monkeypatch.setattr(
        "backend.app.agents.orchestrator.retrieve_operational_knowledge",
        lambda *a, **kw: {
            "retrieval_mode": "UNAVAILABLE",
            "results": [],
            "historical_incidents": [],
            "runbook_references": [],
            "error": "DB unavailable",
        },
    )
    rca_unavail = orchestrator.investigate(db_session, cur_inc)
    assert rca_unavail["retrieval_mode"] == "UNAVAILABLE"
    assert rca_unavail["knowledge_citations"] == []
    assert len(rca_unavail["knowledge_gaps"]) >= 1
    assert rca_unavail["analysis_mode"] == "DETERMINISTIC_FALLBACK"
