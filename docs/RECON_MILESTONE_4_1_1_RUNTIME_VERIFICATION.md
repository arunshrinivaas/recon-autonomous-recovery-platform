# RECON — Milestone 4.1.1: MCP Runtime & Tool Discovery Verification

**Verification Type:** Read-Only Runtime & Tool-Discovery Verification  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Date:** 2026-12-18  
**Code Modification Status:** **None** (no application code or tests modified).

---

## 1. Verification Matrix

| # | Verification Item | Status | Observed Evidence |
|---|---|---|---|
| 1 | `recon-ops-mcp` & `recon-rag-mcp` STDIO startup/shutdown | **VERIFIED** | Both servers started via `StdioServerParameters` (`python -m backend.app.mcp.ops_server` / `rag_server`), served `ListToolsRequest` & `CallToolRequest`, and exited cleanly (`pgrep -fl "backend.app.mcp"` -> `no_leaked_mcp_processes`). |
| 2 | Tool discovery & valid schemas | **VERIFIED** | `McpToolset.get_tools()` discovered all 6 `recon-ops-mcp` tools and 3 `recon-rag-mcp` tools with valid `parameters_json_schema` properties (`inspect_consumer_lag`, `inspect_database_consistency`, `get_historical_incident_reference`, `get_runbook_reference`, etc.). |
| 3 | ADK `rca_planner_adk` discovery & invocation via `McpToolset` | **VERIFIED** | `build_adk_mcp_toolsets()` returned 2 `McpToolset`s under `RECON_MCP_MODE=stdio`; `ts.get_tools()`, `McpTool.run_async(...)`, and `await ts.close()` executed end-to-end. |
| 4 | Operational tools genuinely usable through ADK integration | **VERIFIED** | `McpTool.run_async` invoked `inspect_kafka_health` on `recon-ops-mcp` and `retrieve_operational_knowledge` on `recon-rag-mcp`; all 6 `ops` + 3 `rag` tools invoked in `test_real_mcp_stdio_invocation_and_adk_orchestrator_integration`. |
| 5 | RAG invoked once per investigation (no duplicate in-process call) | **VERIFIED** | With `RECON_MCP_MODE=stdio`, `orchestrator.investigate()` recorded `mcp_used=True`, `fallback_used=False`, and `in_proc_calls == []`. |
| 6 | Timeout, failure & malformed response trigger fallback | **VERIFIED** | `timeout_seconds=0.0001` returned `ok=False` (`timed out`); simulated MCP crash recorded `mcp_used=False`, `fallback_used=True`, `fallback_reason="simulated MCP crash"`, and completed `DETERMINISTIC_FALLBACK` RCA. |
| 7 | Fallback does not duplicate or hide failures | **VERIFIED** | `incident.evidence_json["mcp_telemetry"]` explicitly records `fallback_used` and `fallback_reason`; fallback runs only when `rag_data is None`. |
| 8 | Correlation IDs, provenance, bounds & untrusted-data flags | **VERIFIED** | `correlation_id` propagated across `CallToolRequest` and responses; `recon-rag-mcp` returns `untrusted_reference_data: true`, `citation_reference`, `source_version`, and bounded `limit`/`top_k`. |
| 9 | No recovery execution, approval, DLQ replay, or state mutation | **VERIFIED** | Tool inventory contains zero `execute`/`approve`/`reject`/`replay`/`sql`/`shell`/`write`/`delete` tools; `Recovery` remains `PENDING`/`NOT_STARTED`. |
| 10 | Subprocess cleanup | **VERIFIED** | `await ts.close()` and `call_mcp_tool_sync()` context managers closed all STDIO processes (`no_leaked_mcp_processes`). |

---

## 2. Actual Execution Commands & Results

1. **Live ADK `McpToolset` Discovery, Invocation & Teardown (`RECON_MCP_MODE=stdio`):**
   - `toolset_count: 2`
   - `toolset[0]_tools`: `['inspect_consumer_lag', 'inspect_database_consistency', 'inspect_incident', 'inspect_kafka_health', 'inspect_recent_deployments', 'search_application_logs']`
   - `toolset[1]_tools`: `['get_historical_incident_reference', 'get_runbook_reference', 'retrieve_operational_knowledge']`
   - `all_toolsets_closed: True`
2. **PostgreSQL 16.15 Integration & Subprocess Check (`task-2055`):**
   - Command: `RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests/test_mcp_integration.py backend/tests/test_adk_rag_integration.py -v && pgrep -fl "backend.app.mcp" || echo "no_leaked_mcp_processes"`
   - Result: **`6 passed in 17.98s`**; `no_leaked_mcp_processes`.

---

## 3. Unverified Behavior

- **Live Gemini ADK `Runner` Loop:** Autonomous multi-turn tool selection by Gemini inside `google.adk.runners.Runner` using `McpToolset` was not exercised live because no `GEMINI_API_KEY` / `GOOGLE_API_KEY` is configured in this environment.

---

## 4. Defects Found & Recommended Fixes (Minor / Non-Blocking)

1. **Raw SQL text in `structured_error()` (`backend/app/mcp/common.py`):** When a database error occurs in `recon-ops-mcp` (observed when querying an uninitialized DB), `structured_error()` returns `str(exc)`, which includes the SQLAlchemy `[SQL: ...]` statement.  
   - *Fix required (minor):* Sanitize SQLAlchemy/DB exception messages in `structured_error()` to return `f"Database error: {type(exc).__name__}"` without raw SQL text.
2. **Import-time `McpToolset` binding (`backend/app/agents/orchestrator.py`):** `rca_planner_adk.tools` evaluates `build_adk_mcp_toolsets()` at module import time based on `settings.mcp_mode`, whereas `InvestigationOrchestrator.investigate()` reads `settings.mcp_mode` dynamically per call.  
   - *Fix required (minor):* Document that `RECON_MCP_MODE` must be set at process startup (or build `Agent` toolsets dynamically when `Runner` is used).
