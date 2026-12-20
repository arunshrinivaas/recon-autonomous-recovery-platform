# RECON — Milestone 3.2: Hybrid RAG Retrieval Engine

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**References:** `docs/RECON_MILESTONE_3_0_RAG_ARCHITECTURE_AUDIT.md`, `docs/RECON_MILESTONE_3_1_IMPLEMENTATION.md`

---

## 1. Architecture & Files Changed

- **`backend/app/services/rag/retrieval_service.py` (new):** Read-only `RagRetrievalService` implementing `retrieve_operational_knowledge(query, filters, top_k)` with `RetrievalFilters`, `RetrievedChunk`, and `RetrievalResponse`.
- **`backend/app/services/rag/__init__.py` (updated):** Exported retrieval service and dataclasses.
- **`backend/tests/test_rag_retrieval.py` (new):** Comprehensive PostgreSQL (`pgvector` + `tsvector`) and SQLite lexical-fallback retrieval tests.

*ADK agents/orchestrator, `RecoveryExecutor`, reconciliation, RBAC, and AUREN integration were left untouched.*

---

## 2. Hybrid Retrieval & Reciprocal Rank Fusion (RRF)

1. **Semantic Retrieval (PostgreSQL `pgvector` only):**
   - Embeds the query once via `ModelGateway.embed_texts([cleaned_query], task_type="RETRIEVAL_QUERY")` without regenerating document embeddings.
   - Queries `RagChunk.embedding` (`cast(..., Vector(768)).cosine_distance(query_vec)`) over eligible `ACTIVE` chunks.
2. **Keyword Retrieval:**
   - **PostgreSQL:** Builds a sanitized `to_tsquery('english', ...)` expression against `RagChunk.search_tsv` (GIN-indexed) and ranks with `func.ts_rank_cd`.
   - **SQLite:** Deterministic lexical scoring over active chunks matching heading/title (`+2.0`) and content (`+1.0` + bounded term-frequency bonus), tie-broken by `chunk_id`.
3. **Reciprocal Rank Fusion (RRF, `k = 60` default):**
   - `rrf_score = (1 / (k + semantic_rank)) + (1 / (k + keyword_rank))`
   - Deduplicates by `chunk_id`, preserves `semantic_rank` and `keyword_rank`, sets `retrieval_method` (`HYBRID` | `SEMANTIC_ONLY` | `KEYWORD_ONLY`), and sorts deterministically by `(-round(rrf_score, 12), semantic_rank, keyword_rank, chunk_id)`.
4. **Metadata Filtering & Eligibility Enforcement:**
   - Always enforces `RagDocument.status == "ACTIVE"` (excluding `SUPERSEDED`/`ARCHIVED`).
   - Filters by `source_type`, `incident_type`, `service_name`, `doc_version`, `merchant_id` (`NULL` global or matching merchant), and `include_synthetic`.
   - For `HISTORICAL_INCIDENT`, verifies `Incident.status == "RESOLVED"` and `Recovery.verification_status == "VERIFIED"` + `execution_status == "COMPLETED"`.

---

## 3. Example Retrieval Result & Performance

In `test_hybrid_retrieval_rrf_dedup_filtering_and_degradation` on PostgreSQL 16.15 + `pgvector` (`0.8.6`):
- Query `"kafka consumer lag_count"` (`top_k=5`):
  - `retrieval_mode = "HYBRID"`, `embedding_available = True`, `semantic_count >= 1`, `keyword_count >= 1`.
  - Top result: `source_type = "RUNBOOK"`, `source_version = "v2"`, `retrieval_method = "HYBRID"`, `rrf_score = 1/(60+1) + 1/(60+1) = 0.03278689`.
  - End-to-end test execution (including corpus seeding + 6 retrieval queries + `pgvector` failure test) completed in **0.58s** on PostgreSQL and **0.09s** on SQLite.

---

## 4. Degraded-Mode Behaviour

- **Empty/whitespace query:** Returns `RetrievalResponse(results=[], retrieval_mode="UNAVAILABLE", final_count=0)` without calling the embedding provider.
- **Embedding provider unavailable / circuit open:** Degrades to `retrieval_mode = "KEYWORD_ONLY"` (`embedding_available = False`) and never reports `HYBRID`.
- **PostgreSQL vector query exception:** Logs `rag.retrieve vector_error=<ExceptionType>` (without raw query or PII) and degrades to `KEYWORD_ONLY`.
- **SQLite demo/test mode:** Uses deterministic lexical fallback and reports `KEYWORD_ONLY`.

---

## 5. Test Results

- **PostgreSQL 16.15 + Real Kafka + Real `pgvector` (`task-1938`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v`
  - Result: **`76 passed in 78.96s (0:01:18)`** (0 failed, 0 skipped).
- **Default SQLite Suite + Demo DB Check (`task-1937`):**
  - Command: `backend/.venv/bin/python -m pytest backend/tests -v && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
  - Result: **`67 passed, 9 skipped in 12.66s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-1938`).
  - `backend/recon.db`: untouched (`recon.db txns: 5`).

---

## 6. Known Limitations & Recommendation for Milestone 3.3

- **Limitations:** Semantic retrieval requires PostgreSQL + `pgvector` and a configured `GEMINI_API_KEY` / `GOOGLE_API_KEY`; SQLite mode and unconfigured-key environments use lexical retrieval (`KEYWORD_ONLY`).
- **Recommendation for Milestone 3.3 (ADK Orchestrator & RCA Integration):**
  - Expose `retrieve_operational_knowledge()` as a read-only tool in `backend/app/agents/tools.py`, wire it into `InvestigationOrchestrator.investigate()` before `rca_recovery_planner`, add `retrieved_citations` and `retrieval_mode` to `ExplainableRCASchema`, and verify prompt-injection isolation, citation fidelity, and deterministic fallback.
