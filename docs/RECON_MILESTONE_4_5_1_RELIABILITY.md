# RECON — Milestone 4.5.1: Live Agentic Investigation Reliability

**Date:** 2026-12-19  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Active Provider:** OpenRouter (`z-ai/glm-5.3:free`, `RECON_LLM_ALLOW_PAID_FALLBACK=false`)  
**Verdict:**  
- **Reliability, Pacing, `Retry-After` Respect, Concurrency Control, Partial-AI Evidence Preservation & Recovery Safety:** **PASS**  
- **Full Live 5-Scenario `LIVE_AI_INVESTIGATION` Completion:** **BLOCKED BY UPSTREAM OPENROUTER `:free` CAPACITY (`HTTP 429`: `"z-ai/glm-5.3:free is temporarily rate-limited upstream"`)** — all 5 scenarios completed safely via `DETERMINISTIC_FALLBACK` without falsely claiming live AI completion.

---

## 1. Read-Only Bottleneck Audit Findings

1. **Where 429s Occurred (Milestone 4.5 `task-2376` / `task-2385` & direct probe):**
   - Direct OpenRouter probe returned `HTTP 429` with header `retry-after: 5` and upstream message: `z-ai/glm-5.3:free is temporarily rate-limited upstream`.
   - In multi-turn ADK execution, each `transfer_to_agent` hop and tool continuation is a separate LLM request (3–6+ requests per incident; up to `18,074` tokens). Back-to-back requests burst-triggered `429` during root-agent reasoning, tool-call continuation, and final synthesis.
2. **Previous Gaps Identified:**
   - `OpenAICompatibleAdkLlm` did not wait/retry on `Retry-After` (even for `5s`), immediately failing the ADK run.
   - `ModelGateway._set_cooldown()` inflated missing/small `Retry-After` values to `60s` and incremented `provider_circuits["openrouter"].failures`, opening the circuit breaker after 3 transient 429s.
   - Concurrent investigations had no inter-request pacing or serialization gate.
   - Partial ADK runs (where specialists/tools ran before hitting 429) did not record `partial` steps in `agent_trace_json` or `partial_ai_execution` / `incomplete_reason` in `model_telemetry`.

---

## 2. Reliability Changes Implemented

1. **Bounded Pacing, Concurrency Gate & `Retry-After` Respect (`backend/app/agents/adk_llm_adapter.py`, `backend/app/services/model_gateway.py`):**
   - Added thread-safe inter-request pacing (`_PACING_LOCK` + `_provider_last_call`, default `RECON_LLM_MIN_REQUEST_INTERVAL_SECONDS=1.5s`) so concurrent ADK investigations stagger requests without blocking asyncio event loops.
   - On `HTTP 429`, parses `Retry-After` (default `5.0s`); performs at most **one** bounded `await asyncio.sleep(retry_after)` retry when `retry_after <= 15.0` and within `AdkRunBudget.max_requests`.
   - Uses actual `retry_after` for `_set_cooldown()` without tripping the auth/outage `CircuitBreaker` on transient 429s.
2. **Partial-AI Evidence Preservation & Honest Fallback Telemetry (`backend/app/agents/orchestrator.py`):**
   - Any ADK-gathered tool evidence in `ctx.shared_evidence` is preserved and not re-executed by `_complete_deterministic_evidence()`.
   - When ADK stops before producing valid `ExplainableRCASchema`, `agent_trace` records `"status": "partial"` for already-delegated specialists, and `model_telemetry` records `partial_ai_execution`, `incomplete_reason`, `rate_limit_hits`, and strict `provenance="DETERMINISTIC_FALLBACK"`.

---

## 3. Live 5-Scenario Execution (`task-2443`, 10s inter-scenario pacing)

| Scenario | `incident_type` | `adk_runner` | `requests_used` / `rate_limit_hits` | `specialists_delegated` | `partial_ai_execution` | RAG Mode & Citations | Latency / Tokens | Final Provenance & Reason |
|---|---|---|---|---|---|---|---|---|
| **1. Missing order** (`stdio` MCP) | `MISSING_ORDER` | `true` | `2` / `2` | `[]` | `false` | `KEYWORD_ONLY` (`chk_rb_1`) | `7,184 ms` / `0` tok | `DETERMINISTIC_FALLBACK` (`RATE_LIMIT: HTTP 429`) |
| **2. Kafka lag** | `MISSING_ORDER` | `true` | `4` / `3` | `database_investigator`, `log_investigator`, `kafka_investigator` | **`true`** | `KEYWORD_ONLY` (`chk_rb_1`) | `24,411 ms` / `1,589` tok | `DETERMINISTIC_FALLBACK` (`RATE_LIMIT: HTTP 429`) |
| **3. Deploy regression** | `AMOUNT_MISMATCH` | `true` | `2` / `2` | `[]` | `false` | `KEYWORD_ONLY` (`chk_rb_3`) | `8,497 ms` / `0` tok | `DETERMINISTIC_FALLBACK` (`RATE_LIMIT: HTTP 429`) |
| **4. Payment contradiction** | `PAYMENT_STATE_CONTRADICTION` | `true` | `2` / `2` | `[]` | `false` | `KEYWORD_ONLY` (`chk_rb_4`) | `6,902 ms` / `0` tok | `DETERMINISTIC_FALLBACK` (`RATE_LIMIT: HTTP 429`) |
| **5. Currency mismatch** | `CURRENCY_MISMATCH` | `true` | `2` / `2` | `[]` | `false` | `KEYWORD_ONLY` (`chk_rb_5`) | `7,024 ms` / `0` tok | `DETERMINISTIC_FALLBACK` (`RATE_LIMIT: HTTP 429`) |

- All 5 scenarios respected `Retry-After` (bounded to 1 retry = 2 requests when immediately rate-limited), avoided unbounded retries, preserved partial ADK delegation in Scenario 2 (`partial_ai_execution: true`), and enforced all recovery safety invariants (`PAYMENT_STATE_CONTRADICTION` stayed `INVESTIGATING` with `recovery_operation=null`; others remained `PENDING` approval).

---

## 4. Mocked Concurrency, Safety & Full Regression Suites

| Check | Type | Result |
|---|---|---|
| **Milestone 4.5 / 4.5.1 Suite (`test_milestone_4_5_agentic_acceptance.py`)** | **MOCKED** (ADK delegation, `Retry-After` 429, 401, timeout, budget, concurrent pacing + partial-AI preservation, recovery safety) | **PASS** (`4 passed in 1.42s`) |
| **Full SQLite Suite (`task-2449`)** | **INTEGRATION** | **`84 passed, 9 skipped in 15.47s`** |
| **Frontend Production Build (`task-2449`)** | **BUILD** (`tsc -b && vite build`) | **PASS** (`built in 2.28s`) |
| **Demo DB Preservation (`task-2449`)** | `backend/recon.db` | **PASS** (`recon.db txns: 5`, untouched) |
| **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka (`task-2450`)** | **INTEGRATION** | **`93 passed in 123.26s (0:02:03)`**, `no_leaked_mcp_processes` |
