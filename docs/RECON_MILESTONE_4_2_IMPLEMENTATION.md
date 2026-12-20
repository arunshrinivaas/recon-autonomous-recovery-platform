# RECON — Milestone 4.2: End-to-End Agentic Investigation Acceptance

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Final Acceptance Classification:** **`CONDITIONAL PASS`** — deterministic end-to-end workflow verified across all 5 canonical scenarios, MCP, RAG, PostgreSQL + `pgvector`, and Kafka; live Gemini ADK `Runner` execution remains **`BLOCKED_PENDING_CREDENTIALS`**.

---

## 1. Existing Architecture Findings

1. **ADK Definitions (`backend/app/agents/orchestrator.py`):** `root_orchestrator_adk` and 5 specialist `google.adk.agents.Agent`s (`log_investigator`, `database_investigator`, `kafka_investigator`, `deployment_investigator`, `rca_recovery_planner`) are registered, with `retrieve_operational_knowledge` and `McpToolset`s (when `RECON_MCP_MODE=stdio`) attached to `rca_planner_adk`.
2. **Orchestration Reality:** `InvestigationOrchestrator.investigate()` executes an **evidence-driven deterministic Python pipeline** across Stages 1–3 rather than an autonomous Gemini `Runner` loop:
   - Stage 1 always invokes `database_investigator` and `log_investigator`.
   - Stage 2 dynamically selects `kafka_investigator` and/or `deployment_investigator` only when correlated telemetry warrants them.
   - Stage 3 executes RAG retrieval **exactly once** (via `recon-rag-mcp` when `RECON_MCP_MODE=stdio`, falling back to in-process `retrieve_operational_knowledge` on failure/disabled), calls `ModelGateway.generate_structured()`, and falls back cleanly to `_deterministic_rca()` (`analysis_mode = "DETERMINISTIC_FALLBACK"`).
3. **Read-Only MCP Boundary (`backend/app/mcp/`):** `recon-ops-mcp` (6 tools) and `recon-rag-mcp` (3 tools) are strictly read-only, sanitize DB errors (`DATABASE_ERROR`), and never expose `RecoveryExecutor` or DLQ replay.

---

## 2. Actual Runtime Execution Flow

1. Incident created (`ReconciliationEngine` -> `IncidentService.create_or_get_unresolved()` or `auren_projector.py`).
2. `InvestigationOrchestrator.investigate(db, incident)` runs Stage 1 (`inspect_database_records`, `inspect_application_logs`), Stage 2 (`inspect_kafka_events`, `inspect_recent_deployments` when warranted), and Stage 3 (`recon-rag-mcp` or in-process `retrieve_operational_knowledge` -> `ModelGateway` / `_deterministic_rca()`).
3. Evidence (`rag_retrieval`, `mcp_telemetry`, `auren_envelope`, `contradictory_events`), `rca_json`, and `agent_trace_json` are persisted on `Incident`, and a `PENDING` `Recovery` plan is created (except `PAYMENT_STATE_CONTRADICTION`, where recovery is withheld).
4. Authorized operator approves (`RecoveryExecutor.approve()`) -> executes (`RecoveryExecutor.execute()`) -> independent verification (`RecoveryExecutor.verify()`).

---

## 3. Files Changed

- **`backend/tests/test_milestone4_2_e2e_acceptance.py` (new):** End-to-end 5-scenario agentic investigation + recovery safety acceptance suite.

*(No application or frontend code changes were required; existing implementation satisfied all deterministic, safety, and UI visibility requirements.)*

---

## 4. Scenario-by-Scenario Results (`test_five_canonical_agentic_investigation_scenarios_and_safety`)

| # | Scenario | Specialists Invoked | RAG & RCA Outcome | Recovery & Safety Outcome | Status |
|---|---|---|---|---|---|
| 1 | **Kafka consumer lag** | `database`, `log`, `kafka`, `rca_recovery_planner` (`deployment` **not** invoked) | Cited runbook (`kafka_consumer_lag`), `analysis_mode=DETERMINISTIC_FALLBACK`, hypothesis identified Kafka lag | `Recovery` stayed `PENDING` / `NOT_STARTED` | **PASS** |
| 2 | **Missing order after successful payment** | `database`, `log`, `kafka`, `rca_recovery_planner` | Cited runbook + verified historical incident | Approved -> Executed -> Independently `VERIFIED` -> `Incident` `RESOLVED` | **PASS** |
| 3 | **Payment state contradiction** | `database`, `log`, `kafka`, `rca_recovery_planner` | Both events preserved in `contradictory_events`, `requires_reconciliation=True`, RCA identified contradiction | **Zero** `Recovery` records created; auto-recovery blocked | **PASS** |
| 4 | **Deployment regression (`checkout-api`)** | `database`, `log`, `deployment`, `rca_recovery_planner` | RCA attributed `AMOUNT_MISMATCH` to `checkout-api` regression | `Recovery` stayed `PENDING` / `NOT_STARTED` | **PASS** |
| 5 | **Database/order currency mismatch (`INR` vs `USD`)** | `database`, `log`, `rca_recovery_planner` | `CURRENCY_MISMATCH` identified | `REFUNDED` / currency guard blocked execution (`409 Conflict`) | **PASS** |

---

## 5. MCP & RAG Invocation Evidence

- Tested with `RECON_MCP_MODE=stdio` on PostgreSQL 16.15 + `pgvector` (`6.58s` for all 5 scenarios) and `RECON_MCP_MODE=disabled` on SQLite (`0.14s`).
- `incident.evidence_json["mcp_telemetry"]` confirmed `mcp_mode="stdio"`, `mcp_used=True`, `fallback_used=False`, and single RAG execution per investigation.
- Subprocess check after full suite: `no_leaked_mcp_processes`.

---

## 6. Live Gemini ADK Execution

- **Status:** **`BLOCKED_PENDING_CREDENTIALS`**
- **Check:** `GEMINI_API_KEY` and `GOOGLE_API_KEY` are both unset (`gemini_key_set: False google_key_set: False`).
- Live Gemini ADK `Runner` multi-turn tool calling, token usage, and live LLM latency remain unverified and were not fabricated.

---

## 7. Recovery Security Verification

- RCA generation never executes recovery (`Recovery` stays `PENDING` / `NOT_STARTED`, or `None` for contradictions).
- MCP tools have zero mutation/approval/execution/replay capabilities.
- `RecoveryExecutor` enforces `APPROVED` status, expiry, `FOR UPDATE` row locking, `VERIFIED` terminal immutability, `AWAITING_MANUAL_INTERVENTION`/`BLOCKED` on `422`, and `409` blocks on `REFUNDED` / `PENDING` / currency mismatches.

---

## 8. Frontend Verification

Inspected `src/pages/TransactionDetailsPage.tsx`, `src/components/transactions/TransactionDetails.tsx`, `src/api/client.ts`, and `src/types/recon.ts`:
- Displays incident status (`StatusLabel`), verification checks, `agent_trace` + `analysis_mode` (`LIVE_AI_INVESTIGATION` vs `DETERMINISTIC_FALLBACK`), `Retrieved operational knowledge` (`retrieval_mode`, `title`, `section_heading`, `source_type`, `source_version`, `excerpt`, `citation_reference`, `knowledge_gaps`), 3-state backend recovery bar (`approval_status`, `execution_status`, `verification_status`), `ExecutionReport`, `VerificationPanel`, `EvidencePanel`, `RecoveryPlan`, and `ApprovalPanel`.
- Production build (`tsc -b && vite build`) passed cleanly.

---

## 9. Full Test & Build Results

- **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka + Subprocess Check (`task-2103`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v && pgrep -fl "backend.app.mcp" || echo "no_leaked_mcp_processes"`
  - Result: **`85 passed in 106.71s (0:01:46)`** (0 failed, 0 skipped); `no_leaked_mcp_processes`.
- **Default SQLite Suite + Frontend Build + Demo DB (`task-2102`):**
  - Command: `backend/.venv/bin/python -m pytest backend/tests -v && npm run build && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
  - SQLite Result: **`76 passed, 9 skipped in 14.62s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-2103`).
  - Frontend Build: `tsc -b && vite build` passed in **2.47s**.
  - `backend/recon.db`: untouched (`recon.db txns: 5`).

---

## 10. Remaining Defects & Limitations

- **Live Gemini Execution (`BLOCKED_PENDING_CREDENTIALS`):** Requires provisioning `GEMINI_API_KEY` or `GOOGLE_API_KEY` to verify live ADK `Runner` multi-turn tool calling and live `gemini-embedding-001` latency/recall.
- **Orchestration Mode:** Specialist selection is currently deterministic Python logic inside `InvestigationOrchestrator.investigate()`, with `McpToolset` and `ModelGateway` wired for live Gemini when credentials are provided.
