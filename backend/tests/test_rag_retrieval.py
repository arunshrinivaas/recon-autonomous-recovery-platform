"""Milestone 3.2 Regression Tests: Hybrid RAG Retrieval (pgvector + tsvector RRF & SQLite fallback)."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import GatewayConfig, ModelGateway
from backend.app.services.rag import (
    RagIngestionService,
    RagRetrievalService,
    RetrievalFilters,
)


def _basis_vec(axis: int, dims: int = 768) -> list[float]:
    v = [0.0] * dims
    v[axis % dims] = 1.0
    return v


def _seed_corpus(db: Session, gw: ModelGateway, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKeyForRetrievalTests")

    def _fake_embed(*, api_key, model_name, texts, dimensions, task_type):
        out = []
        for t in texts:
            tl = t.lower()
            if "kafka" in tl or "lag" in tl:
                out.append(_basis_vec(0, dimensions))
            elif "422" in tl or "missing order" in tl or "reconstruct" in tl:
                out.append(_basis_vec(1, dimensions))
            elif "contradiction" in tl or "conflicting" in tl:
                out.append(_basis_vec(2, dimensions))
            else:
                out.append(_basis_vec(3, dimensions))
        return out

    monkeypatch.setattr(gw, "_invoke_google_embeddings", _fake_embed)
    ing = RagIngestionService(db, gateway=gw)

    # 1. Runbook v1 then v2 (v1 becomes SUPERSEDED)
    ing.ingest_runbook(
        source_id="rb_kafka",
        title="Kafka Lag Playbook",
        markdown_text="# Kafka Lag Playbook\n\n## Symptoms\nOld superseded lag note.\n",
        doc_version="v1",
        service_tags=["kafka"],
    )
    ing.ingest_runbook(
        source_id="rb_kafka",
        title="Kafka Lag Playbook",
        markdown_text=(
            "# Kafka Lag Playbook\n\n"
            "## Symptoms\nConsumer lag_count exceeds 50 on recon.transactions.events.\n\n"
            "## Recovery\nUse RETRY_DOWNSTREAM after confirming zero duplicate orders.\n"
        ),
        doc_version="v2",
        service_tags=["kafka", "orders"],
    )

    ing.ingest_runbook(
        source_id="rb_missing_order",
        title="Missing Order Playbook",
        markdown_text=(
            "# Missing Order Playbook\n\n"
            "## Validation\nHTTP 422 missing items blocks reconstruction as AWAITING_MANUAL_INTERVENTION.\n"
        ),
        doc_version="v1",
        service_tags=["orders", "auren"],
    )

    # 2. Verified historical incident (merchant_a, non-synthetic)
    run_id = uuid.uuid4().hex[:6]
    txn = Transaction(
        id=f"txn_ret_{run_id}",
        provider_transaction_id=f"pay_ret_{run_id}",
        merchant_reference=f"ORD-RET-{run_id}",
        merchant_id="merchant_a",
        amount=Decimal("4999.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(txn)
    db.flush()

    inc = Incident(
        id=f"inc_ret_{run_id}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="RESOLVED",
        description="Payment succeeded but order missing; HTTP 422 avoided via preserved items.",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Order persistence dropped after capture."}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    rec = Recovery(
        id=f"rec_ret_{run_id}",
        incident_id=inc.id,
        idempotency_key=f"idem_ret_{run_id}",
        proposed_action="Reconstruct missing order",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        approval_status="APPROVED",
        execution_status="COMPLETED",
        verification_status="VERIFIED",
        execution_result="RECONSTRUCTED",
    )
    db.add_all([inc, rec])
    db.commit()
    ing.ingest_verified_incident(inc.id)
    return inc


def test_hybrid_retrieval_rrf_dedup_filtering_and_degradation(db_session: Session, monkeypatch):
    gw = ModelGateway(GatewayConfig(embedding_dimensions=768))
    inc = _seed_corpus(db_session, gw, monkeypatch)
    svc = RagRetrievalService(db_session, gateway=gw, rrf_k=60, max_top_k=10)
    is_pg = db_session.bind is not None and db_session.bind.dialect.name == "postgresql"

    # 1. Empty query -> UNAVAILABLE
    empty_res = svc.retrieve_operational_knowledge("   ", top_k=5)
    assert empty_res.retrieval_mode == "UNAVAILABLE"
    assert empty_res.final_count == 0

    # 2. Hybrid retrieval on PostgreSQL vs Lexical fallback on SQLite
    res1 = svc.retrieve_operational_knowledge("kafka consumer lag_count", top_k=5)
    res2 = svc.retrieve_operational_knowledge("kafka consumer lag_count", top_k=5)
    assert res1.final_count >= 1
    assert [r.chunk_id for r in res1.results] == [r.chunk_id for r in res2.results]  # deterministic
    assert len({r.chunk_id for r in res1.results}) == len(res1.results)  # deduplicated
    assert all("Old superseded lag note" not in r.content for r in res1.results)  # no SUPERSEDED

    if is_pg:
        assert res1.retrieval_mode == "HYBRID"
        assert res1.embedding_available is True
        assert res1.semantic_count >= 1
        assert res1.keyword_count >= 1
        top = res1.results[0]
        if top.semantic_rank and top.keyword_rank:
            expected_rrf = round((1.0 / (60 + top.semantic_rank)) + (1.0 / (60 + top.keyword_rank)), 8)
            assert top.rrf_score == pytest.approx(expected_rrf, abs=1e-7)
            assert top.retrieval_method == "HYBRID"
    else:
        assert res1.retrieval_mode == "KEYWORD_ONLY"
        assert res1.embedding_available is False

    # 3. Metadata filters: merchant_id + source_type + incident_type + service_name + doc_version
    hist_a = svc.retrieve_operational_knowledge(
        "order persistence",
        filters=RetrievalFilters(
            source_type="HISTORICAL_INCIDENT",
            incident_type="MISSING_ORDER",
            merchant_id="merchant_a",
        ),
        top_k=5,
    )
    assert hist_a.final_count == 1
    assert hist_a.results[0].source_id == inc.id

    hist_b = svc.retrieve_operational_knowledge(
        "order persistence",
        filters=RetrievalFilters(source_type="HISTORICAL_INCIDENT", merchant_id="merchant_b"),
        top_k=5,
    )
    assert hist_b.final_count == 0  # isolated from merchant_a

    rb_v1 = svc.retrieve_operational_knowledge(
        "422",
        filters=RetrievalFilters(source_type="RUNBOOK", service_name="auren", doc_version="v1"),
        top_k=5,
    )
    assert rb_v1.final_count == 1
    assert rb_v1.results[0].source_version == "v1"

    # 4. top_k boundary clamping
    bounded = svc.retrieve_operational_knowledge("kafka", top_k=100)
    assert bounded.final_count <= 10

    # 5. Ineligible incident exclusion (if incident is later marked OPEN/unverified)
    inc.status = "OPEN"
    db_session.commit()
    hist_after_reopen = svc.retrieve_operational_knowledge(
        "order persistence",
        filters=RetrievalFilters(source_type="HISTORICAL_INCIDENT", merchant_id="merchant_a"),
    )
    assert hist_after_reopen.final_count == 0

    # 6. Embedding provider failure -> degrades to KEYWORD_ONLY (never reports HYBRID)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    degraded = svc.retrieve_operational_knowledge("HTTP 422 missing items", top_k=5)
    assert degraded.retrieval_mode == "KEYWORD_ONLY"
    assert degraded.embedding_available is False
    assert degraded.final_count >= 1
    assert all(r.retrieval_method == "KEYWORD_ONLY" for r in degraded.results)

    # 7. PostgreSQL vector-search exception -> degrades safely to KEYWORD_ONLY
    if is_pg:
        monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKeyForRetrievalTests")
        monkeypatch.setattr(
            svc,
            "_semantic_candidates",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("pgvector index error")),
        )
        vec_err = svc.retrieve_operational_knowledge("HTTP 422 missing items", top_k=5)
        assert vec_err.retrieval_mode == "KEYWORD_ONLY"
        assert vec_err.final_count >= 1
        assert "pgvector search failed" in (vec_err.error or "")
