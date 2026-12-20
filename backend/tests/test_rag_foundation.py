"""Milestone 3.1 Regression Tests: RAG Foundation (pgvector, embeddings, PII, chunking, ingestion)."""

import json
import uuid
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.rag import RagChunk, RagDocument
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import GatewayConfig, ModelGateway
from backend.app.services.rag import (
    RagIngestionService,
    chunk_markdown,
    redact_pii,
)


def _unit_vec(seed_idx: int, dims: int = 768) -> list[float]:
    v = [0.0] * dims
    v[seed_idx % dims] = 1.0
    return v


def test_pii_redaction_before_embedding():
    raw = (
        'Customer arun.kumar@example.in paid via arun@okicici, phone +91 9876543210, '
        'PAN ABCDE1234F, token Bearer sk-supersecret1234567890, '
        '{"line1": "42 MG Road", "postal_code": "560001"}'
    )
    redacted = redact_pii(raw)
    assert "arun.kumar@example.in" not in redacted
    assert "arun@okicici" not in redacted
    assert "9876543210" not in redacted
    assert "ABCDE1234F" not in redacted
    assert "sk-supersecret1234567890" not in redacted
    assert "42 MG Road" not in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_UPI_ID]" in redacted
    assert "[REDACTED_PHONE]" in redacted
    assert "[REDACTED_PAN]" in redacted
    assert "[REDACTED_SECRET]" in redacted
    assert "[REDACTED_ADDRESS]" in redacted


def test_deterministic_chunking_preserves_headings_and_code_blocks():
    md = (
        "# Kafka Runbook\n\n"
        "## Symptoms\n"
        "Consumer lag exceeds 50.\n\n"
        "## Commands\n"
        "```bash\n"
        "# Not a heading inside code\n"
        "kafka-consumer-groups --describe\n"
        "```\n"
    )
    c1 = chunk_markdown(md, doc_title="Kafka Runbook")
    c2 = chunk_markdown(md, doc_title="Kafka Runbook")
    assert c1 == c2
    assert len(c1) == 2
    assert c1[0].section_heading == "Symptoms"
    assert c1[0].heading_path == "Kafka Runbook > Symptoms"
    assert c1[1].section_heading == "Commands"
    assert "# Not a heading inside code" in c1[1].content
    assert "```" in c1[1].content


def test_embedding_service_batching_retry_redaction_and_failure(monkeypatch):
    gw = ModelGateway(
        GatewayConfig(
            embedding_model="gemini-embedding-001",
            embedding_dimensions=768,
            embedding_batch_size=2,
            max_retries=1,
            base_backoff_seconds=0.0,
        )
    )
    # 1. Missing API key -> graceful unavailable
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    no_key = gw.embed_texts(["hello"])
    assert no_key.available is False
    assert no_key.embeddings == []

    # 2. Batching + rate-limit retry + success
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeSecretKeyValue123456")
    calls = {"count": 0}

    def _fake_invoke(*, api_key, model_name, texts, dimensions, task_type):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError(f"429 rate limit for key={api_key}")
        return [_unit_vec(i, dimensions) for i in range(len(texts))]

    monkeypatch.setattr(gw, "_invoke_google_embeddings", _fake_invoke)
    res = gw.embed_texts(["t1", "t2", "t3"])
    assert res.available is True
    assert res.model == "gemini-embedding-001"
    assert res.dimensions == 768
    assert len(res.embeddings) == 3
    assert calls["count"] == 3  # 1 failed + 1 retry for batch1, 1 for batch2

    # 3. Persistent failure redacts API key and opens circuit breaker
    def _always_fail(*, api_key, model_name, texts, dimensions, task_type):
        raise RuntimeError(f"503 unavailable api_key={api_key}")

    monkeypatch.setattr(gw, "_invoke_google_embeddings", _always_fail)
    for _ in range(3):
        fail_res = gw.embed_texts(["x"])
        assert fail_res.available is False
        assert "AIzaFakeSecretKeyValue123456" not in (fail_res.error or "")
        assert "[REDACTED]" in (fail_res.error or "")
    assert gw.embedding_circuit.state == "OPEN"
    blocked = gw.embed_texts(["x"])
    assert blocked.available is False
    assert "circuit breaker" in (blocked.error or "").lower()


def test_runbook_versioning_duplicate_skip_and_incremental_updates(db_session: Session, monkeypatch):
    gw = ModelGateway(GatewayConfig(embedding_dimensions=768))
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestKey")
    embed_calls: list[list[str]] = []

    def _fake_invoke(*, api_key, model_name, texts, dimensions, task_type):
        embed_calls.append(list(texts))
        return [_unit_vec(i + len(embed_calls), dimensions) for i in range(len(texts))]

    monkeypatch.setattr(gw, "_invoke_google_embeddings", _fake_invoke)
    svc = RagIngestionService(db_session, gateway=gw)

    md_v1 = "# Playbook\n\n## Section A\nAlpha text.\n\n## Section B\nBeta text.\n"
    r1 = svc.ingest_runbook(source_id="rb_test", title="Playbook", markdown_text=md_v1)
    assert r1.status == "INGESTED"
    assert r1.version == 1
    assert r1.chunks_total == 2
    assert r1.chunks_embedded == 2
    assert len(embed_calls) == 1
    assert len(embed_calls[0]) == 2

    # Duplicate ingestion -> UNCHANGED, zero new embedding calls
    r_dup = svc.ingest_runbook(source_id="rb_test", title="Playbook", markdown_text=md_v1)
    assert r_dup.status == "UNCHANGED"
    assert r_dup.version == 1
    assert len(embed_calls) == 1

    # Incremental update: only Section B changes -> only 1 chunk embedded, Section A reused!
    md_v2 = "# Playbook\n\n## Section A\nAlpha text.\n\n## Section B\nBeta text UPDATED.\n"
    r2 = svc.ingest_runbook(source_id="rb_test", title="Playbook", markdown_text=md_v2)
    assert r2.status == "UPDATED"
    assert r2.version == 2
    assert r2.chunks_total == 2
    assert r2.chunks_embedded == 2
    assert len(embed_calls) == 2
    assert len(embed_calls[1]) == 1  # Only changed Section B embedded

    docs = db_session.scalars(
        select(RagDocument).where(RagDocument.source_id == "rb_test").order_by(RagDocument.version.asc())
    ).all()
    assert len(docs) == 2
    assert docs[0].status == "SUPERSEDED"
    assert docs[1].status == "ACTIVE"

    # Verify vector round-trip & metadata (works on both SQLite and PostgreSQL)
    chunks_v2 = db_session.scalars(
        select(RagChunk).where(RagChunk.document_id == docs[1].id).order_by(RagChunk.chunk_index.asc())
    ).all()
    assert len(chunks_v2) == 2
    assert chunks_v2[0].embedding_model == "gemini-embedding-001"
    assert chunks_v2[0].embedding_version == "768d"
    assert len(chunks_v2[0].embedding or []) == 768

    # If PostgreSQL, verify pgvector extension, HNSW & GIN indexes, and TSVECTOR trigger
    if db_session.bind is not None and db_session.bind.dialect.name == "postgresql":
        ext = db_session.execute(text("SELECT extname FROM pg_extension WHERE extname='vector'")).scalar()
        assert ext == "vector"
        idxs = {
            row[0]
            for row in db_session.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename='rag_chunks'")
            ).fetchall()
        }
        assert "ix_rag_chunks_embedding_hnsw" in idxs
        assert "ix_rag_chunks_search_tsv_gin" in idxs
        tsv_hit = db_session.execute(
            text(
                "SELECT id FROM rag_chunks WHERE document_id = :doc_id "
                "AND search_tsv @@ plainto_tsquery('english', 'UPDATED')"
            ),
            {"doc_id": docs[1].id},
        ).scalar()
        assert tsv_hit == chunks_v2[1].id


def test_historical_incident_eligibility_gates_out_unverified_ai(db_session: Session, monkeypatch):
    gw = ModelGateway(GatewayConfig(embedding_dimensions=768))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    svc = RagIngestionService(db_session, gateway=gw)

    run_id = uuid.uuid4().hex[:6]
    txn = Transaction(
        id=f"txn_rag_{run_id}",
        provider_transaction_id=f"pay_rag_{run_id}",
        merchant_reference=f"ORD-RAG-{run_id}",
        amount=Decimal("2500.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(txn)
    db_session.flush()

    # 1. Unverified / OPEN incident with AI RCA -> MUST be skipped
    inc_unverified = Incident(
        id=f"inc_unv_{run_id}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Unverified incident for customer@example.in",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Unverified AI guess"}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(inc_unverified)
    db_session.flush()
    res_skip = svc.ingest_verified_incident(inc_unverified.id)
    assert res_skip.status == "SKIPPED_INELIGIBLE"

    # 2. RESOLVED incident + VERIFIED & COMPLETED recovery -> eligible (and PII-redacted)
    inc_ok = Incident(
        id=f"inc_ok_{run_id}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="RESOLVED",
        description="Order missing for customer@example.in",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Order persistence dropped after capture."}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    rec_ok = Recovery(
        id=f"rec_ok_{run_id}",
        incident_id=inc_ok.id,
        idempotency_key=f"idem_rag_{run_id}",
        proposed_action="Reconstruct order",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        approval_status="APPROVED",
        execution_status="COMPLETED",
        verification_status="VERIFIED",
        execution_result="AUREN reconstruct-order: RECONSTRUCTED",
    )
    db_session.add_all([inc_ok, rec_ok])
    db_session.commit()

    res_ok = svc.ingest_verified_incident(inc_ok.id)
    assert res_ok.status == "INGESTED"
    assert res_ok.embedding_available is False  # Graceful when no API key configured
    chk = db_session.scalar(
        select(RagChunk)
        .join(RagDocument, RagChunk.document_id == RagDocument.id)
        .where(RagDocument.source_id == inc_ok.id)
    )
    assert chk is not None
    assert "customer@example.in" not in chk.content
    assert "[REDACTED_EMAIL]" in chk.content
    assert "RECONSTRUCT_ORDER" in chk.content
