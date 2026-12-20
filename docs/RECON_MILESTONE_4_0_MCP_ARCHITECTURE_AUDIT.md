# RECON — Milestone 4.0: MCP Architecture & Integration Readiness Audit

**Audit Type:** Read-Only Technical Architecture Audit  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Date:** 2026-12-18  
**Confirmation:** No application source code, database schemas, migrations, dependencies, configuration, or runtime infrastructure were modified.

---

## 1. Existing Architecture Findings

1. **Google ADK Orchestration & Specialist Agents (`backend/app/agents/orchestrator.py`, `backend/app/agents/tools.py`):**
   - `root_orchestrator_adk` (`gemini-2.5-flash`) coordinates 5 specialist `Agent`s: `log_investigator`, `database_investigator`, `kafka_investigator`, `deployment_investigator`, and `rca_recovery_planner`.
   - `InvestigationOrchestrator.investigate()` runs evidence-driven dynamic specialist selection in Stages 1–2 (`inspect_database_records`, `inspect_application_logs`, `inspect_kafka_events`, `inspect_recent_deployments`), executes `retrieve_operational_knowledge()` (registered on `rca_planner_adk.tools`) before Stage 3, and synthesizes `ExplainableRCASchema` via `ModelGateway` (`gemini-2.5-flash` / `gemini-2.0-flash-lite` + deterministic fallback).
   - `google.adk.tools.mcp_tool.mcp_toolset` is bundled in `google-adk`, but the `mcp` Python SDK is **not installed** in `backend/.venv` (`ModuleNotFoundError: No module named 'mcp'`).
2. **Database & Service Boundaries (`backend/app/database.py`, `backend/app/models/`, `backend/app/services/`):**
   - Dual-mode SQLAlchemy 2.0 (`RECON_DATABASE_MODE=sqlite|postgresql`), 26 tables across 5 Alembic revisions (through `b4c9d1e2f301` enabling `pgvector` `0.8.6` + `rag_documents` + `rag_chunks`).
   - All business logic is cleanly encapsulated in services (`ReconciliationEngine`, `IncidentService`, `OutboxService`, `RagIngestionService`, `RagRetrievalService`, `RecoveryExecutor`, `AuthService`).
3. **Kafka Event Bus (`backend/app/services/kafka_publisher.py`, `kafka_consumer.py`, `backend/app/api/system.py`):**
   - `aiokafka` publisher and 3 consumer groups (`recon-incident-investigation`, `recon-analytics`, `recon-notifications`) with durable `ConsumerProcessedEvent` idempotency, `KafkaDlqEvent` persistence, and `GET /api/system/health` + `GET/POST /api/system/dlq` (`dlq:read`, `dlq:replay`).
4. **RAG Knowledge Services (`backend/app/services/rag/`):**
   - `RagIngestionService` (PII-redacted, versioned `ACTIVE`/`SUPERSEDED`, `VERIFIED`+`RESOLVED` historical incidents only) and `RagRetrievalService` (PostgreSQL `pgvector` + `tsvector` RRF + SQLite lexical fallback).
5. **Recovery & AUREN Integration (`backend/app/services/recovery_executor.py`, `auren_client.py`, `backend/app/api/recovery.py`):**
   - `RecoveryExecutor` enforces PostgreSQL `FOR UPDATE` row locking, `APPROVED` state + TTL expiry, terminal `VERIFIED` protection, `AWAITING_MANUAL_INTERVENTION`/`BLOCKED` for `422` invalid context, idempotency keys, and `AuditLog` persistence.
   - `AurenRecoveryClient` calls AUREN `/api/v1/internal/recovery/*` using `X-Service-Token` and `X-Idempotency-Key`.
6. **Authentication & RBAC (`backend/app/api/auth.py`, `backend/app/services/auth_service.py`):**
   - Cookie-backed persistent `OperatorSession` + CSRF validation + `require_permission(...)` across all routes (`system:read`, `incidents:read`, `incidents:investigate`, `transactions:read`, `recovery:read`, `recovery:approve`, `recovery:reject`, `recovery:execute`, `dlq:read`, `dlq:replay`, `system:admin`).

---

## 2. MCP Adoption Opportunities & Rejected Use Cases

| Capability | Recommendation | Rationale |
|---|---|---|
| **Operational Log & Deployment Inspection** (`recon-ops-mcp`) | **ADOPT (Read-Only Tool)** | Standardizes cross-agent and external IDE/SRE client access to correlated `ApplicationLog` and `DeploymentRecord` queries without raw DB access. |
| **Database Read-Only Parity Inspection** (`recon-ops-mcp`) | **ADOPT (Read-Only Tool)** | Exposes `inspect_database_records` (strictly scoped by `transaction_id`/`merchant_reference`, zero raw SQL) via typed schemas. |
| **Kafka Health, Lag & DLQ Inspection** (`recon-kafka-mcp`) | **ADOPT (Read-Only Tool/Resource)** | Provides standardized telemetry for consumer lag, `KafkaEvent`, and `KafkaDlqEvent` inspection; useful both to `kafka_investigator` and SRE tooling. |
| **RAG Operational Knowledge Retrieval** (`recon-rag-mcp`) | **ADOPT (Read-Only Tool + Resource)** | Exposes `retrieve_operational_knowledge` and read-only `recon://runbooks/{doc_id}` resources cleanly with `ACTIVE`-only and `merchant_id` filters. |
| **AUREN Read-Only Verification Inspection** (`recon-auren-mcp`) | **ADOPT (Read-Only Tool)** | Wraps `auren_recovery_client.verify_order()` (`GET /api/v1/internal/recovery/verify/{mref}`) for read-only cross-system state checks. |
| **DLQ Replay** | **DEFER / GUARDED** | Mutating (`dlq:replay`); keep behind authenticated FastAPI `/api/system/dlq/{id}/replay` initially; only expose via MCP if bound to operator RBAC + audit. |
| **Recovery Approval / Execution (`RecoveryExecutor`)** | **REJECT** | LLMs/MCP tools must never approve or execute financial recovery; must remain strictly inside human-authenticated FastAPI + `RecoveryExecutor`. |
| **Raw SQL / Arbitrary Shell / Filesystem** | **REJECT** | Violates least privilege, prompt-injection containment, and tenant/PII boundaries. |
| **Direct AUREN DB Writes** | **REJECT** | Violates system ownership; AUREN owns commerce tables. |

---

## 3. Proposed Component Architecture & Data Flow

```mermaid
flowchart LR
    ADK["Google ADK Root Orchestrator & 5 Specialists (Primary Orchestrator)"]
    MCPClient["ADK MCPToolset (Stdio / Streamable HTTP)"]
    Auth["RBAC & Service Token Guard + Audit Middleware"]
    
    subgraph MCPServers["RECON MCP Server Layer (Thin Adapters — Zero Business Logic Duplication)"]
        OpsMCP["recon-ops-mcp (Logs, DB Parity, Deployments, System Health)"]
        KafkaMCP["recon-kafka-mcp (Kafka Lag, Events, DLQ Read)"]
        RagMCP["recon-rag-mcp (Hybrid RAG Search & Runbook Resources)"]
        AurenMCP["recon-auren-mcp (Read-Only Order/Payment Verify)"]
    end

    Services["Existing RECON Service Layer (tools.py, RagRetrievalService, kafka_consumer_manager, AurenRecoveryClient)"]
    PG[("PostgreSQL 16.15 + pgvector")]
    Kafka["Apache Kafka"]
    AurenAPI["AUREN Internal Verify API"]

    ADK --> MCPClient
    MCPClient --> Auth
    Auth --> OpsMCP & KafkaMCP & RagMCP & AurenMCP
    OpsMCP & KafkaMCP & RagMCP --> Services
    AurenMCP --> Services
    Services --> PG & Kafka & AurenAPI
```

**Transport Strategy:**
- **Local Development / In-Process Testing:** `STDIO` transport spawned per-toolset with inherited/scoped env vars (zero network exposure).
- **Future Distributed Deployment:** `Streamable HTTP` transport behind TLS + mutual service-token / operator-scoped bearer auth, enabling independent scaling of `recon-rag-mcp` or `recon-kafka-mcp` while `InvestigationOrchestrator` remains the single ADK coordinator.

---

## 4. MCP Server & Tool/Resource Inventory

Naming convention: `recon.<domain>.<action>` (tools) and `recon://<domain>/<path>` (resources), versioned via server metadata (`v1`).

| Server | Type | Name | Underlying Service | Permission |
|---|---|---|---|---|
| `recon-ops-mcp` | Tool | `recon.ops.get_transaction_parity` | `tools.inspect_database_records` | `transactions:read` |
| `recon-ops-mcp` | Tool | `recon.ops.get_correlated_logs` | `tools.inspect_application_logs` | `incidents:read` |
| `recon-ops-mcp` | Tool | `recon.ops.get_recent_deployments` | `tools.inspect_recent_deployments` | `system:read` |
| `recon-ops-mcp` | Resource | `recon://incidents/{incident_id}/evidence` | `IncidentService` | `incidents:read` |
| `recon-kafka-mcp` | Tool | `recon.kafka.get_transaction_events` | `tools.inspect_kafka_events` | `system:read` |
| `recon-kafka-mcp` | Tool | `recon.kafka.get_dlq_summary` | `KafkaDlqEvent` query | `dlq:read` |
| `recon-kafka-mcp` | Resource | `recon://kafka/health` | `kafka_consumer_manager` | `system:read` |
| `recon-rag-mcp` | Tool | `recon.rag.retrieve_knowledge` | `RagRetrievalService` | `incidents:read` |
| `recon-rag-mcp` | Resource | `recon://runbooks/{doc_id}` | `RagDocument` (`ACTIVE` only) | `incidents:read` |
| `recon-auren-mcp` | Tool | `recon.auren.verify_order_state` | `auren_recovery_client.verify_order` | `recovery:read` |

---

## 5. ADK-to-MCP Integration Approach

1. Retain `InvestigationOrchestrator` and the 5 `google.adk.agents.Agent` specialists as the primary orchestration layer (no LangChain/LangGraph).
2. Add an optional `RECON_MCP_MODE=disabled|stdio|http` (default `disabled` during migration, preserving deterministic in-process execution).
3. When enabled, `MCPToolset` connects to `recon-ops-mcp`, `recon-kafka-mcp`, `recon-rag-mcp`, and `recon-auren-mcp` with strict Pydantic input/output schemas and falls back to direct in-process `backend.app.agents.tools` calls if an MCP server is unavailable.

---

## 6. Security & Authorization Model

- **Read-Only by Default:** All Phase 1 MCP tools are strictly read-only; no SQL, shell, filesystem, or recovery mutation endpoints are exposed.
- **No Recovery Execution via MCP/LLM:** `RecoveryExecutor.approve()`, `reject()`, and `execute()` remain exclusively behind human-authenticated FastAPI endpoints (`recovery:approve`, `recovery:execute`) + CSRF + `AuditLog`.
- **Auth & Tenant Isolation:** Streamable HTTP requires `X-MCP-Service-Token` (HMAC-compared) plus propagated `X-Correlation-ID` and `merchant_id` context; `recon-rag-mcp` enforces `is_synthetic=False` in `PRODUCTION` and `ACTIVE`-only documents.
- **Untrusted Data Handling:** All MCP tool outputs and retrieved documents remain wrapped in `<untrusted_reference_data>` delimiters before LLM consumption.

---

## 7. Failure Handling & Observability Strategy

- **Timeouts & Retries:** Bounded per-tool timeout (`<= 5.0s`), bounded retries (`1` retry for idempotent read-only tools), and circuit breaking on Streamable HTTP transport.
- **Graceful Degradation:** If any MCP server times out or exits, ADK falls back to in-process read-only service calls (or `UNAVAILABLE` for RAG) and records the degraded mode in `incident.evidence_json` and `agent_trace_json`.
- **Observability:** Structured logs (`mcp.tool_call server=... tool=... latency_ms=... status=... correlation_id=...`) without logging PII or secrets; `AuditLog` entries for any privileged inspection.

---

## 8. Implementation Phases, Dependencies & Acceptance Criteria

- **Dependencies:** Add `mcp>=1.0.0` (only when Milestone 4.1 begins). No Redis, LangChain, or LangGraph.
- **Phases:**
  1. **Milestone 4.1:** Install `mcp`, build thin STDIO `recon-ops-mcp` + `recon-rag-mcp` adapters reusing `tools.py` and `RagRetrievalService`, add unit + schema + security boundary tests.
  2. **Milestone 4.2:** Add `recon-kafka-mcp` + `recon-auren-mcp` (read-only verify) and wire `MCPToolset` behind `RECON_MCP_MODE` in `InvestigationOrchestrator` with in-process fallback.
  3. **Milestone 4.3:** Add Streamable HTTP transport with HMAC token auth, correlation propagation, and end-to-end PostgreSQL + Kafka + MCP regression tests.
- **Acceptance Criteria:** Zero raw SQL/shell/filesystem tools; zero recovery mutation tools; identical `ExplainableRCASchema` outputs vs direct tools; `< 50 ms` STDIO overhead; full fallback on MCP server crash; all existing 78+ tests remain green.

---

## 9. Risks, Limitations & Unresolved Decisions

- **Risks:** Process startup latency if spawning multiple STDIO servers per investigation (mitigate via pooled/long-lived STDIO sessions or local Streamable HTTP); schema drift between `tools.py` and MCP wrappers (mitigate by sharing Pydantic models).
- **Unresolved Decisions:** Whether external SRE IDE clients (e.g., Claude Desktop / Antigravity) will connect to `recon-rag-mcp` directly, which determines when Streamable HTTP + operator OAuth/token mapping is prioritized.

---

## 10. Final Recommendation: **APPROVE WITH CONDITIONS**

**Rationale:** RECON's service layer (`tools.py`, `RagRetrievalService`, `kafka_consumer_manager`, `AurenRecoveryClient`) is already cleanly decoupled from FastAPI and `RecoveryExecutor`, making thin, read-only MCP adapters low-risk and genuinely useful for standardizing telemetry and RAG access across ADK and external SRE tooling.

**Conditions:**
1. All initial MCP tools must be **strictly read-only**; `RecoveryExecutor` and `dlq:replay` must remain outside MCP in Phase 1.
2. MCP servers must **reuse existing services** without duplicating business logic or introducing raw SQL/shell/filesystem access.
3. ADK must retain an **in-process fallback** so investigations never fail if an MCP server is unavailable.

**First Implementation Milestone:** **Milestone 4.1 — Read-Only `recon-ops-mcp` & `recon-rag-mcp` (STDIO)** reusing `backend/app/agents/tools.py` and `RagRetrievalService`.

**Blockers:** `mcp` Python package is not yet installed in `backend/.venv` (expected; add `mcp>=1.0.0` at the start of Milestone 4.1).
