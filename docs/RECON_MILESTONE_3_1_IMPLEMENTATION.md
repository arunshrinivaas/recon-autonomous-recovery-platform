# RECON — Milestone 3.1: RAG Foundation Implementation

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Architecture Reference:** `docs/RECON_MILESTONE_3_0_RAG_ARCHITECTURE_AUDIT.md`

---

## 1. Implemented Components

### 1.1 Database Foundation & Alembic Migration
- **Dependency:** Added `pgvector>=0.3.6` (`pgvector-0.5.1` installed in `backend/.venv` and added to `backend/requirements.txt`).
- **ORM Models (`backend/app/models/rag.py`, registered in `backend/app/models/__init__.py`):**
  - `RagDocument` (`rag_documents`): Stores `source_type` (`RUNBOOK` | `HISTORICAL_INCIDENT`), `source_id`, `version`, `doc_version`, `status` (`ACTIVE` | `SUPERSEDED` | `ARCHIVED`), `title`, `source_path`, `content_hash`, `metadata_json`, `merchant_id`, `is_synthetic`, `created_at`, `updated_at`, with unique constraint `(source_type, source_id, version)`.
  - `RagChunk` (`rag_chunks`): Stores `document_id`, `chunk_index`, `section_heading`, `heading_path`, `content`, `content_hash`, `metadata_json`, `embedding` (`EmbeddingVector(768)` -> `pgvector.Vector(768)` on PostgreSQL, JSON-serialized `Text` on SQLite), `embedding_model`, `embedding_version`, `search_tsv` (`TSVECTOR` on PostgreSQL, nullable `Text` on SQLite), and `created_at`.
- **Alembic Migration (`backend/alembic/versions/b4c9d1e2f301_add_pgvector_and_rag_tables.py`):**
  - Enables `CREATE EXTENSION IF NOT EXISTS vector` on PostgreSQL.
  - Creates `rag_documents` and `rag_chunks`.
  - Creates `ix_rag_chunks_embedding_hnsw` (`USING hnsw (embedding vector_cosine_ops)`), `ix_rag_chunks_search_tsv_gin` (`USING gin (search_tsv)`), and trigger `trg_rag_chunks_tsv` on PostgreSQL.
  - Remains SQLite-compatible without requiring `pgvector`.

### 1.2 Embedding Service (`backend/app/services/model_gateway.py`)
- Added `ModelGateway.embed_texts(texts, task_type="RETRIEVAL_DOCUMENT") -> EmbeddingResponse` using `gemini-embedding-001` (`768` dimensions) via `google-genai`.
- Supports bounded batching (`<= 32` texts/call), configurable timeout, bounded exponential-backoff retries with rate-limit (`429`) handling, dedicated `embedding_circuit` breaker, API key redaction in error strings, and graceful `EmbeddingResponse(available=False, ...)` when no key is configured or the provider fails.

### 1.3 Knowledge Ingestion (`backend/app/services/rag/`)
- **PII Redaction (`pii_redactor.py`):** Scrubs emails, UPI VPAs, Indian phone numbers, PANs, secret tokens, and JSON address fields before chunking/embedding.
- **Deterministic Chunking (`chunker.py`):** Heading-aware markdown chunker (`chunk_markdown`) preserving `section_heading`, `heading_path`, fenced code blocks, and `content_hash`; plus `build_verified_incident_summary()` for verified historical incidents.
- **Incremental Ingestion (`ingestion_service.py`):**
  - `RagIngestionService.ingest_runbook()` / `ingest_runbooks_dir("docs/runbooks")`: Deduplicates unchanged documents by `content_hash`, marks prior versions `SUPERSEDED`, increments `version`, and reuses embeddings for unchanged chunks on incremental updates.
  - `RagIngestionService.ingest_verified_incident()`: Strictly gates on `Incident.status == "RESOLVED"` and `Recovery.verification_status == "VERIFIED"` + `execution_status == "COMPLETED"`, skipping unverified AI incidents (`SKIPPED_INELIGIBLE`).
- **Curated Runbooks (`docs/runbooks/`):** Added `kafka_consumer_lag.md`, `missing_order_recovery.md`, and `payment_state_contradiction.md`.

*Note: ADK retrieval tool integration, `RecoveryExecutor`, reconciliation logic, RBAC, and AUREN integration were intentionally left untouched in Milestone 3.1.*

---

## 2. Test Execution Results

1. **Alembic Migration on Fresh PostgreSQL 16.15 Database (`recon_rag_mig_test`):**
   - `RECON_DATABASE_MODE=postgresql RECON_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_rag_mig_test" backend/.venv/bin/alembic upgrade head` -> `b4c9d1e2f301 (head)` (cleanly applied from empty DB; temporary DB dropped afterward).
2. **Full RECON PostgreSQL 16.15 + Real Kafka Suite (`task-1913`):**
   - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v`
   - Result: **`75 passed in 78.70s (0:01:18)`** (0 failed, 0 skipped), including all 5 tests in `backend/tests/test_rag_foundation.py` (verifying `pgvector` extension, HNSW & GIN indexes, `TSVECTOR` trigger, vector round-trip, embedding batch/retry/failure, PII redaction, incremental updates, and historical incident eligibility).
3. **Full RECON Default SQLite Suite & Demo DB Preservation (`task-1912`):**
   - Command: `backend/.venv/bin/python -m pytest backend/tests -v && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
   - Result: **`66 passed, 9 skipped in 13.07s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-1913`).
   - Demo DB: `backend/recon.db` untouched (`recon.db txns: 5`).

---

## 3. Outstanding Limitations & Recommended Next Milestone

- **Limitations:**
  - Live `gemini-embedding-001` API calls require `GEMINI_API_KEY` / `GOOGLE_API_KEY` at runtime; automated tests validate batching, retries, and circuit-breaker behavior via mocked `ModelGateway._invoke_google_embeddings`.
  - Retrieval/ranking (`pgvector` cosine + `tsvector` RRF) and ADK `rca_recovery_planner` integration are not yet wired (deferred by design to Milestone 3.2).
- **Recommended Next Milestone (Milestone 3.2 — Hybrid Retrieval & ADK Integration):**
  - Implement `RagRetrievalService` (`pgvector` HNSW + PostgreSQL `tsvector` RRF + SQLite lexical fallback) with `merchant_id` and `is_synthetic` isolation, wire read-only `retrieve_operational_knowledge()` into `backend/app/agents/tools.py` and `orchestrator.py`, and add citation/latency/relevance evaluation tests.
