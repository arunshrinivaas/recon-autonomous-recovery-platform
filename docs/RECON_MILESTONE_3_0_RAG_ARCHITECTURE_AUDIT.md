# RECON — Milestone 3.0: RAG Architecture & Repository Audit

**Audit Type:** Read-Only Architecture & Design Audit  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Date:** 2026-12-18  
**Confirmation:** No application code, database schemas, migrations, dependencies, configuration, or tests were modified.

---

## 1. Current-State Findings

### 1.1 Existing Embedding, Vector Search, or Retrieval Functionality
- **Finding:** **None exists.** A full search of `backend/app/` and `backend/requirements.txt` confirmed zero references to embeddings, vector columns, `pgvector`, semantic retrieval, or RAG pipelines (`chunk` appears only in `backend/app/synthetic/generator.py` for batch DB inserts).

### 1.2 Database & Migration Readiness
- **Dual-Mode Engine (`backend/app/config.py`, `backend/app/database.py`):** Supports `RECON_DATABASE_MODE=sqlite` (default, `backend/recon.db`) and `RECON_DATABASE_MODE=postgresql` (`psycopg[binary]>=3.2.0`, pooled with `pool_size=10`, `max_overflow=20`).
- **PostgreSQL & `pgvector` Availability (Verified):** Local PostgreSQL is **16.15** (`Homebrew`). Querying `pg_available_extensions` confirmed **`vector` version `0.8.6` is available** on the server (`installed_version = None`, not yet enabled in any migration).
- **Alembic Migrations (`backend/alembic/versions/`):** Four migrations exist (`6d1f928e5cbb` baseline, `56d5b07e696d` Kafka consumer idempotency, `87fb9fa17633` DLQ events, `aa0a54aa2dad` operators/sessions).

### 1.3 Historical Incident & Operational Models
- **`Transaction` (`backend/app/models/transaction.py`):** Includes `id`, `provider_transaction_id`, `merchant_reference`, `correlation_id`, `customer_id`, `merchant_id`, `amount`, `currency`, `payment_status`, `payment_method`, `gateway_name`, `psp_bank`, `is_synthetic`, and `data_origin` (`SYNTHETIC` | `AUREN` | `DEMO`).
- **`Incident` (`backend/app/models/incident.py`):** Stores `incident_type`, `severity`, `status`, `description`, `evidence_json`, `rca_json`, `agent_trace_json`, `detected_at`, `updated_at`.
- **`Recovery` (`backend/app/models/recovery.py`):** Stores `operation_type`, `target`, `proposed_action`, `reason`, `expected_result`, `risk`, `approval_status`, `execution_status`, `verification_status`, `execution_result`, `before_state_json`, `after_state_json`.
- **`AuditLog` (`backend/app/models/audit.py`):** Immutable audit trail per incident.
- **Documentation (`docs/`):** 32 markdown files covering architecture, data flow, incident scenario catalog, recovery safety, Kafka hardening, and AUREN integration.

### 1.4 Google ADK Orchestrator & Model Gateway
- **Orchestrator (`backend/app/agents/orchestrator.py`):** Uses `google-adk>=0.5.0` with `root_orchestrator_adk` and 5 specialist `Agent`s (`log_investigator`, `database_investigator`, `kafka_investigator`, `deployment_investigator`, `rca_recovery_planner`). Specialist tools in `backend/app/agents/tools.py` are strictly read-only.
- **Model Gateway (`backend/app/services/model_gateway.py`):** Uses `google-genai` (`3.11.1`) with `gemini-2.5-flash` primary, `gemini-2.0-flash-lite` fallback, `12.0s` timeout, `2` retries, `4096` token budget, and `CircuitBreaker` (`threshold=3`, `reset=60s`). Falls back to `_deterministic_rca()` when no API key is set or the circuit is open. Currently has `generate_structured()` only; **no embedding method exists**.

---

## 2. RAG Knowledge Sources Design

### 2.1 Historical Incident Knowledge (`source_type = "HISTORICAL_INCIDENT"`)
**Indexing Gate (Strict):** Only index incidents with **`Recovery.verification_status == "VERIFIED"`** and **`Incident.status == "RESOLVED"`**. Never index unverified AI-generated hypotheses (`DETERMINISTIC_FALLBACK` or `LIVE_AI_INVESTIGATION` without `VERIFIED` execution) as confirmed resolutions.

**Indexed Fields (PII-Redacted):**
- `incident_id`, `incident_type`, `severity`, `service_tags`
- `merchant_id` (nullable; `NULL` for global pattern or scoped to merchant), `data_origin`, `is_synthetic`
- `summary_text`: Incident description + redacted evidence summary + verified RCA `primary_hypothesis` + `verified_recovery_operation` (`operation_type`, `target`, `execution_result`, `verification_outcome`)
- `resolved_at`, `verified_by` (role/service, no personal email if avoidable)

### 2.2 Operational Runbook Knowledge (`source_type = "RUNBOOK"`)
**Sources:** Markdown runbooks under `docs/runbooks/` (Kafka lag/DLQ, PostgreSQL lock/pool exhaustion, payment/order reconciliation, AUREN internal recovery playbooks) and curated `docs/*.md` architecture/playbook sections.

**Preserved Metadata:**
- `doc_id` (stable slug, e.g., `runbook-kafka-consumer-lag`), `source_path`, `title`
- `section_heading` and `heading_path` (e.g., `Kafka Operations > Consumer Lag > Recovery`)
- `doc_version` (frontmatter version + content `sha256` hash)
- `status`: `ACTIVE` | `SUPERSEDED` | `ARCHIVED`
- `service_tags` (e.g., `["kafka", "orders", "auren"]`)

---

## 3. Retrieval Architecture (PostgreSQL + `pgvector`)

### 3.1 Storage Decision
Use **PostgreSQL 16.15 + `pgvector` (`0.8.6`)** inside RECON's existing database rather than a separate vector database:
- `pgvector` `0.8.6` is already available on the operational PostgreSQL server.
- Keeps relational metadata filtering, transactional updates, backups, and RBAC in one operational store.
- **SQLite compatibility:** SQLite remains supported for local demo/unit tests via a lexical fallback over `rag_documents` / `rag_chunks` (without requiring `pgvector` extension SQL).

### 3.2 Ingestion, Chunking & Incremental Re-Indexing
- **Runbooks:** Heading-aware markdown splitter (`400–600` tokens target, `60`-token overlap, never splitting fenced code blocks or tables). Compute `content_sha256` per document and per chunk; skip unchanged chunks on re-ingest and mark removed/updated versions `SUPERSEDED`.
- **Historical Incidents:** Event-driven or post-verification hook (`RECOVERY_VERIFIED` outbox event or scheduled batch indexer) inserts one canonical summary chunk per verified incident (`source_id = incident.id`, `doc_version = verification_timestamp`).

### 3.3 Embedding Model Recommendation
- **Model:** `gemini-embedding-001` via the already-installed `google-genai` (`3.11.1`) SDK, configured with `output_dimensionality=768` (good balance of recall, HNSW memory footprint, and PostgreSQL index speed).
- **Gateway Extension:** Add `ModelGateway.embed_texts(texts: list[str], task_type: str)` sharing the existing `GEMINI_API_KEY` / `GOOGLE_API_KEY`, bounded timeout (`10s`), retries (`2`), batch cap (`<= 32` texts/call), and dedicated `CircuitBreaker`.

### 3.4 Hybrid Retrieval, Filtering & Ranking
1. **Metadata Pre-Filter:**
   - `status = 'ACTIVE'`
   - `is_synthetic = False` when `RECON_ENVIRONMENT == 'PRODUCTION'`
   - `merchant_id IS NULL OR merchant_id = :merchant_id`
   - Optional `incident_type` / `service_tags` boost or filter
2. **Hybrid Search (PostgreSQL):**
   - **Vector:** Cosine distance (`<=>`) using `pgvector` HNSW index (`vector(768)`), top-20 candidates.
   - **Lexical:** PostgreSQL `tsvector` + `plainto_tsquery` GIN index (essential for exact error codes like `HTTP 422`, `PAYMENT_STATE_CONTRADICTION`, `MissingGreenlet`, or `consumer_group` names), top-20 candidates.
   - **Fusion & Threshold:** Reciprocal Rank Fusion (`RRF`, `k=60`) + minimum cosine similarity threshold (e.g., `>= 0.55` for vector-only hits) returning top-5 chunks.
3. **Source Attribution:** Each returned item carries `chunk_id`, `source_type` (`VERIFIED_HISTORICAL_RESOLUTION` | `RUNBOOK`), `doc_id`, `title`, `section_heading`, `doc_version`, `verification_status`, and `score`.

---

## 4. Proposed Schema & Migration Changes

Add a new Alembic migration (PostgreSQL `CREATE EXTENSION IF NOT EXISTS vector;` gated by `dialect.name == "postgresql"`):

1. **`rag_documents`**
   - `id` (`String(64)`, PK), `source_type` (`String(32)`), `source_key` (`String(255)`, unique), `title` (`Text`), `source_path` (`Text`, nullable), `doc_version` (`String(64)`), `content_sha256` (`String(64)`), `status` (`String(24)`, default `ACTIVE`, indexed), `merchant_id` (`String(64)`, nullable, indexed), `data_origin` (`String(32)`), `is_synthetic` (`Boolean`, default `False`), `service_tags_json` (`Text`), `created_at`, `updated_at`.
2. **`rag_chunks`**
   - `id` (`String(64)`, PK), `document_id` (`FK -> rag_documents.id`, `ON DELETE CASCADE`), `chunk_index` (`Integer`), `section_heading` (`Text`), `heading_path` (`Text`), `content` (`Text`), `content_sha256` (`String(64)`), `metadata_json` (`Text`), `embedding` (`Vector(768)` on PostgreSQL; `Text`/JSON fallback or omitted on SQLite), `search_tsv` (`TSVECTOR` generated/maintained on PostgreSQL), `created_at`.
   - Indexes: HNSW cosine index on `embedding` (`vector_cosine_ops`), GIN index on `search_tsv`, composite index on `(document_id, chunk_index)`.
3. **`rag_retrieval_logs`** (optional or stored in `incident.evidence_json` + `AuditLog` to minimize table bloat; storing retrieval trace in `incident.evidence_json["rag_retrieval"]` + `AuditLog` is preferred for Milestone 3.1).

---

## 5. Proposed Modules & File Structure

```text
backend/app/
  models/rag.py                     # RagDocument, RagChunk ORM models
  services/rag/
    __init__.py
    pii_redactor.py                 # Regex/field redaction before embedding
    chunker.py                      # Heading-aware markdown & incident summarizer
    ingestion_service.py            # Incremental hashing, versioning, SUPERSEDED lifecycle
    retrieval_service.py            # Hybrid pgvector + tsvector RRF + SQLite lexical fallback
  agents/tools.py                   # Add read-only retrieve_operational_knowledge()
  services/model_gateway.py         # Add embed_texts() with bounded timeout/circuit breaker
docs/runbooks/                      # Curated operational markdown playbooks
```

---

## 6. ADK Integration Design

1. **Tool:** Add read-only `retrieve_operational_knowledge(db, context)` in `backend/app/agents/tools.py`.
2. **Orchestration Flow (`InvestigationOrchestrator.investigate`):**
   - Stage 1 & 2 remain unchanged (DB, Logs, Kafka, Deployments).
   - Before Stage 3 (`rca_recovery_planner`), call `retrieve_operational_knowledge(db, ctx)` using `incident_type`, `affected_services`, error log messages, and `merchant_id`/`data_origin`.
   - Attach ranked citations to `ctx.shared_evidence["rag_knowledge"]` and record a trace entry in `ctx.agent_trace`.
3. **Prompt & Output Distinction:**
   - Prompt explicitly labels retrieved items by `source_type`: `VERIFIED_HISTORICAL_RESOLUTION` vs `OPERATIONAL_RUNBOOK`.
   - Extend `ExplainableRCASchema` with `retrieved_citations: list[dict] = []` and `retrieval_mode: str = "NONE"` (`HYBRID_PGVECTOR` | `LEXICAL_FALLBACK` | `UNAVAILABLE`).
   - **Deterministic Fallback:** If embedding provider or vector query fails, `retrieval_service` falls back to PostgreSQL `tsvector` / SQLite lexical search; if retrieval fails completely, `rca_recovery_planner` proceeds normally with deterministic RCA (`retrieval_mode = "UNAVAILABLE"`).
4. **Hard Boundary:** RAG output is **advisory only**; it never bypasses `ReconciliationEngine`, `RecoveryExecutor` approval/expiry/idempotency/state-machine guards, or RBAC.

---

## 7. Security & Reliability Considerations

- **Tenant / Merchant & Origin Isolation:** Always filter by `merchant_id IS NULL OR merchant_id = txn.merchant_id` and isolate `is_synthetic = True` records from `PRODUCTION` investigations.
- **PII Minimization:** Redact emails, phone numbers, street addresses, PAN/UPI VPAs, and auth tokens in `pii_redactor.py` before generating embeddings or storing `rag_chunks.content`.
- **Prompt Injection Defense:** Wrap retrieved chunks in explicit data delimiters (`<untrusted_reference_data>`) with system instructions forbidding execution of directives found inside retrieved text; `ExplainableRCASchema` Pydantic validation prevents arbitrary tool calls.
- **Stale / Superseded Runbooks:** Only `status = 'ACTIVE'` documents are eligible for retrieval; superseded versions remain auditable for past incidents without polluting active queries.
- **Auditability:** Record retrieved `chunk_id`s, `doc_version`s, scores, and `retrieval_mode` in `incident.evidence_json["rag_retrieval"]` and `AuditLog`.

---

## 8. Evaluation & Acceptance Criteria

| Dimension | Measurable Test / Criterion |
|---|---|
| **Retrieval Relevance** | Recall@5 >= 0.85 on a curated benchmark of 15–20 canonical incident queries (Kafka lag, missing order, 422 blocked context, payment contradiction). |
| **Historical Incident Matching** | Only `VERIFIED` + `RESOLVED` incidents appear in `VERIFIED_HISTORICAL_RESOLUTION` results; unverified/failed incidents are excluded. |
| **Runbook Retrieval Accuracy** | Top-3 includes the exact target runbook section for error-code and service queries (`HTTP 422`, `PAYMENT_STATE_CONTRADICTION`). |
| **Citation Correctness** | Every cited `doc_id`/`incident_id` in `ExplainableRCASchema.retrieved_citations` exists in the returned retrieval set (zero fabricated citations). |
| **Retrieval Latency** | P95 hybrid retrieval <= 150 ms on local PostgreSQL + `pgvector` (excluding external embedding API; <= 800 ms with embedding). |
| **Provider Failure Fallback** | Simulated embedding timeout / missing `GEMINI_API_KEY` / circuit open falls back cleanly to lexical retrieval or `UNAVAILABLE` without failing `investigate()`. |
| **Incremental Updates** | Re-ingesting modified markdown marks prior version `SUPERSEDED`, embeds only changed chunks, and never returns stale chunks. |
| **Isolation & Redaction** | PII patterns are absent from `rag_chunks`; synthetic incidents are excluded when `environment == "PRODUCTION"`. |

---

## 9. Phased Implementation Sequence

1. **Milestone 3.1 — Schema, `pgvector` Migration & Embedding Gateway:** Enable `vector` extension on PostgreSQL, create `rag_documents`/`rag_chunks` migration (SQLite-safe), and add `ModelGateway.embed_texts()`.
2. **Milestone 3.2 — PII Redactor, Chunking & Ingestion Pipeline:** Build markdown runbook ingestion + `VERIFIED` historical incident indexer with `ACTIVE`/`SUPERSEDED` versioning.
3. **Milestone 3.3 — Hybrid Retrieval & ADK Integration:** Implement `pgvector` + `tsvector` RRF retrieval, lexical fallback, `retrieve_operational_knowledge` tool, and `ExplainableRCASchema` citations.
4. **Milestone 3.4 — Evaluation Suite & Frontend Citation View:** Run relevance/latency/fallback/isolation tests and surface `retrieved_citations` in `TransactionDetailsPage` / `EvidencePanel`.

---

## 10. Risks, Trade-Offs, Unresolved Decisions & Recommendation

- **Risks & Trade-Offs:**
  - *Dual-DB Maintenance:* `pgvector` (`Vector(768)`) and `TSVECTOR` are PostgreSQL-specific; SQLite tests must use a separate lexical path, so vector-specific tests must run against PostgreSQL 16.15 (matching existing `test_pg_concurrency.py` gating).
  - *Embedding API Dependency:* Without `GEMINI_API_KEY` in local/CI environments, vector similarity tests require either mocked deterministic embeddings or lexical fallback verification.
- **Unresolved Decisions:**
  1. Whether `rag_chunks` should also index AUREN-specific runbooks from the AUREN repo or maintain a mirrored `docs/runbooks/` folder inside RECON.
  2. Retention/pruning policy for `SUPERSEDED` runbook chunks over time.
- **Implementation Recommendation:** **Proceed with Milestone 3.1 using PostgreSQL 16.15 + `pgvector` (`0.8.6`) + `google-genai` (`gemini-embedding-001`, 768 dims)**, retaining Google ADK as the orchestrator and keeping all deterministic recovery/RBAC gates untouched.
- **Blockers:** None for starting Milestone 3.1 (`pgvector` `0.8.6` is already available on the local PostgreSQL 16.15 server). Live embedding generation in production/staging will require a configured `GEMINI_API_KEY` / `GOOGLE_API_KEY` and adding the `pgvector` Python package (`pgvector>=0.3.6`) when Milestone 3.1 begins.
