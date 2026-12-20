# RECON — Milestone 4.1: Read-Only MCP Integration

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Architecture Reference:** `docs/RECON_MILESTONE_4_0_MCP_ARCHITECTURE_AUDIT.md`  
**Acceptance Decision:** **PASS**

---

## 1. Dependency & Compatibility Verification

- **Google ADK:** `google-adk==2.17.1` (inspected `google.adk.dependencies._mcp` and `google.adk.tools.mcp_tool.mcp_toolset.McpToolset`).
- **MCP Python SDK:** Installed and pinned `mcp==1.30.0` in `backend/requirements.txt` (compatible with `google-adk 2.17.1` which supports `mcp` 1.x and 2.x).

---

## 2. MCP Server Architecture & Exposed Tools

Both servers use `mcp.server.fastmcp.FastMCP` over `STDIO` transport, open short-lived read-only sessions (`readonly_db_session()` in `backend/app/mcp/common.py` which always rolls back and closes), clamp result limits, validate inputs, propagate `correlation_id`, and return structured JSON errors (`{"ok": false, ...}`).

### 2.1 `recon-ops-mcp` (`backend/app/mcp/ops_server.py`)
1. `inspect_incident(incident_id, correlation_id="")` — wraps `IncidentService.get_incident()`
2. `search_application_logs(transaction_id, incident_id="", correlation_id="", limit=20)` — wraps `tools.inspect_application_logs()`
3. `inspect_database_consistency(transaction_id, correlation_id="")` — wraps `tools.inspect_database_records()`
4. `inspect_kafka_health(correlation_id="")` — read-only `KafkaEvent` lag/failed + `OutboxEvent` pending counts
5. `inspect_consumer_lag(transaction_id, merchant_reference, correlation_id="")` — wraps `tools.inspect_kafka_events()`
6. `inspect_recent_deployments(limit=10, correlation_id="")` — wraps `tools.inspect_recent_deployments()`

### 2.2 `recon-rag-mcp` (`backend/app/mcp/rag_server.py`)
1. `retrieve_operational_knowledge(query, incident_type="", service_name="", source_type="", merchant_id="", include_synthetic=False, top_k=5, correlation_id="")` — wraps `tools.retrieve_operational_knowledge()` (`RagRetrievalService`) and flags `untrusted_reference_data=True`
2. `get_runbook_reference(source_id, correlation_id="")` — fetches `ACTIVE` runbook sections only (excludes `SUPERSEDED`)
3. `get_historical_incident_reference(incident_id, merchant_id="", include_synthetic=False, correlation_id="")` — enforces `Incident.status == "RESOLVED"`, `Recovery.verification_status == "VERIFIED"`, `merchant_id`, and `is_synthetic` gates

---

## 3. Google ADK Integration & Fallback Behavior

- **Configuration (`backend/app/config.py`):** Added `RECON_MCP_MODE=disabled|stdio` (default `disabled`) and `RECON_MCP_TOOL_TIMEOUT_SECONDS=5.0`.
- **ADK `McpToolset` (`backend/app/mcp/client.py`, `backend/app/agents/orchestrator.py`):**
  - `build_adk_mcp_toolsets()` registers `McpToolset(connection_params=StdioConnectionParams(...))` for `recon-ops-mcp` and `recon-rag-mcp` on `rca_planner_adk` when `RECON_MCP_MODE=stdio`.
  - During `InvestigationOrchestrator.investigate()`, when `RECON_MCP_MODE=stdio`, `call_mcp_tool_sync()` invokes `recon-rag-mcp` with bounded timeout (`asyncio.wait_for`) and clean subprocess teardown (`async with stdio_client(...)`).
  - If MCP succeeds, the in-process `retrieve_operational_knowledge()` call is skipped (no duplicate tool execution). If MCP times out, fails, or returns malformed data, the orchestrator records `fallback_used=True` and `fallback_reason` in `incident.evidence_json["mcp_telemetry"]` and falls back to the in-process tool.

---

## 4. Security Boundaries & Process-Level Trust

- **Strictly Read-Only:** Verified zero tools containing `execute`, `approve`, `reject`, `replay`, `sql`, `shell`, `write`, or `delete`. `RecoveryExecutor`, AUREN recovery APIs, and DLQ replay remain completely outside MCP.
- **Process-Level STDIO Trust Boundary:** Because STDIO MCP servers run as local child processes of the RECON backend, authorization relies on the OS process boundary and inherited database credentials rather than per-user RBAC tokens; per-user/per-service bearer authentication is deferred to the future Streamable HTTP milestone.

---

## 5. Test Results & Performance Overhead

- **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka (`task-2039`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v`
  - Result: **`82 passed in 96.75s (0:01:36)`** (0 failed, 0 skipped), including all 4 tests in `backend/tests/test_mcp_integration.py`.
- **Default SQLite Suite + Frontend Build + Demo DB (`task-2038`):**
  - Command: `backend/.venv/bin/python -m pytest backend/tests -v && npm run build && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
  - SQLite Result: **`73 passed, 9 skipped in 13.86s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-2039`).
  - Frontend Build: `tsc -b && vite build` passed in **2.44s**.
  - `backend/recon.db`: untouched (`recon.db txns: 5`).
- **STDIO Process Overhead:** Each per-call STDIO subprocess invocation + DB connect + JSON round-trip added ~1–1.2s in `test_real_mcp_stdio_invocation_and_adk_orchestrator_integration` (10 STDIO calls + orchestrator run completed in `12.63s` total on PostgreSQL) compared with ~1–15 ms for in-process `RagRetrievalService` calls.

---

## 6. Known Limitations

- Per-call STDIO subprocess spawning incurs ~1s startup overhead per tool invocation; persistent STDIO sessions or Streamable HTTP transport (Milestone 4.2/4.3) will eliminate per-call Python startup cost.
- STDIO servers cannot inspect in-memory SQLite (`sqlite://`) databases owned by another process; file-backed SQLite or PostgreSQL is required for STDIO subprocesses.
