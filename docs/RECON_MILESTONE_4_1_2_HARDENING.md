# RECON — Milestone 4.1.2: MCP Security and Startup Hardening

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Verification Reference:** `docs/RECON_MILESTONE_4_1_1_RUNTIME_VERIFICATION.md`

---

## 1. Files Changed

1. **`backend/app/mcp/common.py`:**
   - Hardened `structured_error()` to classify exceptions into stable, sanitized responses (`error_code`: `DATABASE_ERROR` | `VALIDATION_ERROR` | `INTERNAL_ERROR` | `NOT_FOUND_OR_POLICY`, `category`, `correlation_id`, non-sensitive `error`).
   - Stripped SQLAlchemy `[SQL: ...]` / `[parameters: ...]` fragments and redacted DB URLs (`[REDACTED_DB_URL]`) so raw SQL, query parameters, credentials, and stack traces never reach MCP clients.
   - Preserved detailed diagnostics in server-side `recon.mcp.server` warning logs.
2. **`backend/app/mcp/client.py`:**
   - Updated `build_adk_mcp_toolsets()` to explicitly validate `RECON_MCP_MODE in ("disabled", "stdio")` (raising `ValueError` on invalid values) and deduplicate toolset registrations by server module.
3. **`backend/app/agents/orchestrator.py`:**
   - Added `_build_planner_tools()` and `STARTUP_MCP_MODE = settings.mcp_mode` so `rca_planner_adk.tools` binds deterministically at startup without duplicate `McpToolset` entries.
4. **`backend/app/main.py`:**
   - Validated `settings.mcp_mode` during FastAPI `lifespan` startup and logged `mcp_mode`.
5. **`backend/tests/test_mcp_integration.py`:**
   - Added `test_mcp_error_sanitization_never_leaks_sql_or_credentials` (simulated `ProgrammingError` with SQL/params/credentials + live STDIO call against an uninitialized SQLite DB).
   - Added `test_mcp_startup_mode_validation_and_dedup`.

---

## 2. Test & Build Results

- **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka + Subprocess Check (`task-2080`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v && pgrep -fl "backend.app.mcp" || echo "no_leaked_mcp_processes"`
  - Result: **`84 passed in 99.03s (0:01:39)`** (0 failed, 0 skipped); `no_leaked_mcp_processes`.
- **Default SQLite Suite + Frontend Build + Demo DB (`task-2079`):**
  - Command: `backend/.venv/bin/python -m pytest backend/tests -v && npm run build && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
  - SQLite Result: **`75 passed, 9 skipped in 16.14s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-2080`).
  - Frontend Build: `tsc -b && vite build` passed in **2.25s**.
  - `backend/recon.db`: untouched (`recon.db txns: 5`).

---

## 3. Remaining Limitations

- `RECON_MCP_MODE` for `rca_planner_adk.tools` is bound at process startup; dynamic runtime switching without restart is intentionally not introduced.
- Live Gemini ADK `Runner` tool-calling remains unverified without a configured `GEMINI_API_KEY` / `GOOGLE_API_KEY`.
