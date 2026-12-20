# RECON — Milestone 3.3: ADK + RAG Knowledge Integration

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**References:** `docs/RECON_MILESTONE_3_0_RAG_ARCHITECTURE_AUDIT.md`, `docs/RECON_MILESTONE_3_1_IMPLEMENTATION.md`, `docs/RECON_MILESTONE_3_2_IMPLEMENTATION.md`

---

## 1. Architecture & Agent Workflow Changes

- **Read-Only ADK Retrieval Tool (`backend/app/agents/tools.py`):**
  - Added `retrieve_operational_knowledge(db, *, query, incident_type, service_name, source_type, merchant_id, include_synthetic, top_k)`.
  - Calls `RagRetrievalService` read-only, preserves `chunk_id`, `document_id`, `title`, `source_type`, `section_heading`, `heading_path`, `excerpt`, `source_version`, `source_reference`, `citation_reference`, `retrieval_method`, and `rrf_score`, and returns `retrieval_mode` (`HYBRID` | `KEYWORD_ONLY` | `UNAVAILABLE`).
- **ADK Orchestrator & Planner Integration (`backend/app/agents/orchestrator.py`):**
  - Registered `tools=[retrieve_operational_knowledge]` on `rca_planner_adk` (`rca_recovery_planner`).
  - Preserved dynamic specialist selection in Stages 1–2 (specialists are invoked only when warranted by correlated evidence).
  - Before Stage 3 (`rca_recovery_planner`), `InvestigationOrchestrator.investigate()` executes `retrieve_operational_knowledge()` using the incident type, description, and top error log messages, merges `rag_retrieval` telemetry into `incident.evidence_json` (without overwriting `auren_envelope` or `contradictory_events`), and passes retrieved results into `_build_explainable_rca()`.
  - Extended `ExplainableRCASchema` (backward-compatible defaults) with: `retrieval_mode`, `retrieved_knowledge`, `historical_incidents`, `runbook_references`, `knowledge_citations`, `knowledge_gaps`, and qualitative `recommendation_confidence` (`HIGH` | `MEDIUM` | `LOW`).
- **Frontend Investigation View (`src/types/recon.ts`, `src/pages/TransactionDetailsPage.tsx`):**
  - Added a monochromatic "Retrieved operational knowledge" section on `TransactionDetailsPage` displaying `title`, `section_heading`, `source_type`, `source_version`, `excerpt`, `citation_reference`, and `retrieval_mode`.

---

## 2. Example Investigation with Knowledge Citations

In `test_orchestrator_rag_investigation_citations_safety_and_fallbacks` (PostgreSQL 16.15 + `pgvector`):
- Investigating a `MISSING_ORDER` incident (`ORD-CUR-...`) retrieves:
  1. Verified historical incident (`HISTORICAL_INCIDENT`, `v1`, `VERIFIED` + `RESOLVED`)
  2. Active runbook (`RUNBOOK`, `v1`, `Missing Order Playbook — Recovery`)
- `ExplainableRCASchema` outputs `retrieval_mode = "HYBRID"`, `knowledge_citations` referencing real `chunk_id`s, `facts_vs_hypotheses` separating `verified_facts`, `verified_historical_resolutions`, `runbook_guidance`, and `hypotheses`, and leaves the `Recovery` record in `approval_status = "PENDING"`, `execution_status = "NOT_STARTED"`.
- Total PostgreSQL + `pgvector` test execution (corpus seeding + 3 full investigations) completed in **0.62s** (0.09s on SQLite).

---

## 3. Resilience, Fallback & Security Validation

- **Citation Anti-Fabrication:** `_build_explainable_rca()` filters LLM-returned `knowledge_citations` against the actual retrieved `chunk_id` set, stripping any hallucinated citation IDs.
- **Prompt Injection Boundary:** Retrieved chunks are wrapped in `<untrusted_reference_data>` delimiters in the LLM prompt with explicit instructions never to execute directives found inside retrieved text.
- **Degraded Modes:**
  - Embedding provider unavailable -> degrades to `KEYWORD_ONLY`.
  - Vector search error -> degrades to `KEYWORD_ONLY`.
  - Full retrieval unavailability -> sets `retrieval_mode = "UNAVAILABLE"`, records explicit `knowledge_gaps`, and completes deterministic RCA without failing `investigate()`.
- **Advisory Boundary:** RAG never approves, executes, or modifies `Recovery`, `Transaction`, or `Order` records; all execution remains gated by `RecoveryExecutor`, RBAC, and AUREN internal APIs.

---

## 4. Test & Build Results

- **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka (`task-1986`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v`
  - Result: **`78 passed in 85.48s (0:01:25)`** (0 failed, 0 skipped).
- **Default SQLite Suite + Demo DB Check (`task-1977`):**
  - Command: `backend/.venv/bin/python -m pytest backend/tests -v && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
  - Result: **`69 passed, 9 skipped in 12.89s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-1986`).
  - `backend/recon.db`: untouched (`recon.db txns: 5`).
- **Frontend Production Build:** `npm run build` (`tsc -b && vite build`) passed in **2.36s**.

---

## 5. Known Limitations & Next Milestone Recommendation

- **Limitations:** Live Gemini LLM & live `gemini-embedding-001` calls require `GEMINI_API_KEY` / `GOOGLE_API_KEY` at runtime; automated tests validate orchestration, citation filtering, and hybrid `pgvector` + `tsvector` retrieval using deterministic mocks for the external Google API.
- **Recommendation for Next Milestone (Milestone 3.4 — Live RAG Evaluation & Runbook Corpus Expansion):**
  - Run an offline/online retrieval evaluation benchmark (Recall@5, MRR, latency) with live `gemini-embedding-001` when an API key is provisioned, expand `docs/runbooks/` to cover all 12 canonical RECON scenarios, and add an operator-triggered/scheduled historical incident backfill endpoint.
