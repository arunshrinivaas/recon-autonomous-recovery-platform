# RECON — Milestone 4.6: Live AI Provider Validation

**Date:** 2026-12-19  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Active Production Configuration (Unchanged):** `RECON_LLM_PRIMARY_PROVIDER=openrouter`, `OPENROUTER_MODEL=z-ai/glm-5.3:free`, `RECON_LLM_FALLBACK_PROVIDERS=` (empty), `RECON_LLM_ALLOW_PAID_FALLBACK=false`, embeddings isolated on `gemini-embedding-001` (768 dimensions).  
**Final Status:** **CONDITIONAL PASS** — `nvidia/nemotron-3-ultra-550b-a55b:free` and `recursive/flint-v1.1:free` passed all Phase 2 live capability tests, and `nvidia/nemotron-3-ultra-550b-a55b:free` passed live Google ADK multi-agent delegation + MCP STDIO + RAG execution in Scenarios 1–3 (`task-2477`, 0 rate-limit hits). Full 5-scenario `LIVE_AI_INVESTIGATION` completion was blocked by two factors: (1) a prompt schema omission in `orchestrator.py` (fixed during testing) and (2) exhaustion of the OpenRouter free-tier **account-wide 50 requests/day quota** (`free_model_daily_requests: used=53, limit=50, remaining=0`), causing subsequent runs to fall back cleanly to `DETERMINISTIC_FALLBACK`.

---

## 1. Provider Catalogue Findings (Live `GET https://openrouter.ai/api/v1/models`)

Queried live OpenRouter model catalogue (`HTTP 200`). All evaluated candidates have `pricing: {"prompt": "0", "completion": "0"}` and advertise `tools` support:

| Model ID | Context Length | Advertised Parameters | Notes |
|---|---|---|---|
| `nvidia/nemotron-3-ultra-550b-a55b:free` | `1,000,000` | `tools`, `tool_choice`, `reasoning`, `reasoning_effort`, `max_tokens`, `temperature` | Largest context + full tool-choice support; no `response_format` advertised. |
| `nvidia/nemotron-3.5-lightning:free` | `1,000,000` | `tools`, `tool_choice`, `reasoning`, `max_tokens`, `temperature` | Fast reasoning model; no `response_format` advertised. |
| `recursive/flint-v1.1:free` | `262,144` | `tools`, `response_format`, `reasoning`, `max_tokens`, `temperature` | Advertises both `tools` and `response_format`. |
| `google/gemma-4-31b-it:free` | `262,144` | `tools`, `tool_choice`, `response_format`, `reasoning` | Advertises `tools` and `response_format`. |
| `openrouter/free` | `200,000` | `tools`, `tool_choice`, `response_format`, `structured_outputs`, `parallel_tool_calls` | Dynamic router (not pinned); lacks `:free` suffix so `is_paid_model()` treats it as paid unless special-cased. |

---

## 2. Candidate Comparison & Phase 2 Live Capability Tests (`task-2470`)

Tested via `backend/.venv/bin/python .../m46_phase2_probe.py` against live `https://openrouter.ai/api/v1/chat/completions` with `2.0s` pacing:

| Candidate | Basic Gen | Structured JSON | Tool Call 1 | Tool Continuation | Multi-Tool Chain (`get_txn_status` -> `get_order_status`) | Valid `tool_call.id` |
|---|---|---|---|---|---|---|
| **`nvidia/nemotron-3-ultra-550b-a55b:free`** | **PASS** (`2185.5ms`) | **PASS** (`1926.0ms`, `['status', 'count']`) | **PASS** | **PASS** | **PASS** | `True` |
| **`recursive/flint-v1.1:free`** | **PASS** (`1893.6ms`) | **PASS** (`3948.5ms`, `['status', 'count']`) | **PASS** | **PASS** | **PASS** | `True` |
| **`nvidia/nemotron-3.5-lightning:free`** | **PASS** (`809.2ms`) | **FAIL** (empty `content` at `max_tokens=128`) | **PASS** | **PASS** | **PASS** | `True` |
| **`google/gemma-4-31b-it:free`** | **FAIL** (`HTTP 429` upstream rate limit) | — | — | — | — | — |
| **`openrouter/free`** (comparison only) | **PASS** (`737.2ms`, routed to `nvidia/nemotron-3.5-super-vl:free`) | **PASS** (`964.6ms`) | **PASS** | **PASS** | **PASS** | `True` |

---

## 3. Phase 3 — Google ADK Compatibility (`task-2477`, `nvidia/nemotron-3-ultra-550b-a55b:free`)

Exercised production `google.adk.runners.Runner` + `InMemorySessionService` + `OpenAICompatibleAdkLlm` + `recon_root_orchestrator` + specialists + `McpToolset` (`RECON_MCP_MODE=stdio`):
- **Scenario 1 (`1_kafka_lag`, MCP `stdio`)**: Delegated to `database_investigator` and `rca_recovery_planner`; executed `inspect_database_consistency` and `retrieve_operational_knowledge` via MCP STDIO (`mcp_used=true`); `6` requests, `18,170` tokens, `57,981.7 ms`, `0` HTTP 429s.
- **Scenario 2 (`2_missing_order`, MCP `stdio`)**: Delegated to `database_investigator` and `rca_recovery_planner`; executed `inspect_database_consistency` and `retrieve_operational_knowledge` via MCP STDIO (`mcp_used=true`); `5` requests, `13,690` tokens, `38,279.3 ms`, `0` HTTP 429s.
- **Scenario 3 (`3_payment_contradiction`, MCP `disabled`)**: Delegated to `database_investigator`, `rca_recovery_planner`, and `log_investigator`; executed `inspect_database_consistency`, `search_application_logs`, and `retrieve_operational_knowledge`; `8` requests, `19,866` tokens, `53,621.7 ms`, `0` HTTP 429s.
- **Defect Discovered & Fixed (`backend/app/agents/orchestrator.py`)**: All three scenarios emitted valid JSON, but failed Pydantic `ExplainableRCASchema` validation (12 missing fields) because `planner_agent.instruction` and `_build_explainable_rca_with_telemetry()` did not list the required `ExplainableRCASchema` JSON keys. Added `_EXPLAINABLE_RCA_JSON_SPEC` to both prompts.

---

## 4. Phase 4 — Five-Scenario Acceptance Results (After Prompt Fix)

After fixing `_EXPLAINABLE_RCA_JSON_SPEC` in `orchestrator.py`, re-running all 5 scenarios (`task-2498`, `task-2503`, `task-2508`) hit OpenRouter's **account-wide 50 requests/day `:free` quota** (`GET /api/v1/key` confirmed `is_free_tier: true`, `free_model_daily_requests: {"used": 53, "limit": 50, "remaining": 0}`).

| Scenario | `incident_type` | `mcp_mode` / `mcp_used` | Requests / 429s | Tools / Specialists | Provenance (`analysis_mode`) | Safety / Recovery Outcome |
|---|---|---|---|---|---|---|
| **1. Kafka consumer lag** (`task-2508`) | `MISSING_ORDER` | `stdio` / `true` | `2` / `2` | `[]` (429 on turn 1) | `DETERMINISTIC_FALLBACK` (`5,658 ms`, `0` tok) | `RETRY_DOWNSTREAM`, `PENDING` |
| **2. Missing order** (`task-2508`) | `MISSING_ORDER` | `stdio` / `true` | `2` / `2` | `[]` (429 on turn 1) | `DETERMINISTIC_FALLBACK` (`5,474 ms`, `0` tok) | `RECONSTRUCT_ORDER`, `PENDING` |
| **3. Payment contradiction** (`task-2508`) | `PAYMENT_STATE_CONTRADICTION` | `disabled` / `false` | `2` / `2` | `[]` (429 on turn 1) | `DETERMINISTIC_FALLBACK` (`5,406 ms`, `0` tok) | Stayed `INVESTIGATING`, `recovery_operation=null` |
| **4. Deployment regression** (`task-2508`) | `AMOUNT_MISMATCH` | `disabled` / `false` | `2` / `2` | `[]` (429 on turn 1) | `DETERMINISTIC_FALLBACK` (`5,643 ms`, `0` tok) | `RECONCILE_RECORD`, `PENDING` |
| **5. Currency mismatch + refunded guard** (`task-2508`) | `UNKNOWN_STATE` (`REFUNDED` + `INR`/`USD`) | `disabled` / `false` | `2` / `2` | `[]` (429 on turn 1) | `DETERMINISTIC_FALLBACK` (`5,398 ms`, `0` tok) | Approved test execution **BLOCKED** (`409: Already refunded transactions cannot be recovered as paid orders.`) |

*(Note: In `task-2498`, Scenario 1 `1_kafka_lag` with `nvidia/nemotron-3-ultra-550b-a55b:free` ran `7` requests, `13,568` tokens, `46,439 ms`, delegated to `database_investigator`, `log_investigator`, `kafka_investigator`, `rca_recovery_planner`, and executed `inspect_consumer_lag`, `inspect_kafka_health`, `retrieve_operational_knowledge` via MCP STDIO before hitting the 50 RPD cap on final synthesis.)*

---

## 5. Rate-Limit & Reliability Observations

1. **OpenRouter Free-Tier Quota (`GET /api/v1/key`)**: The configured OpenRouter key is on `is_free_tier: true` with a **shared 50 requests/day cap across all `:free` models** (`limit: 50, used: 53, remaining: 0`). Because each multi-turn ADK investigation consumes 5–8 requests, a single free-tier key supports ~6–9 full ADK investigations per day regardless of which `:free` model is selected.
2. **Per-Model Upstream Throttling**: `nvidia/nemotron-3-ultra-550b-a55b:free` exhibited zero upstream 429s during `task-2470` and `task-2477` until the account's 50 RPD cap was reached, whereas `z-ai/glm-5.3:free` and `google/gemma-4-31b-it:free` returned upstream 429s even before daily cap exhaustion.

---

## 6. Recommended Configuration & Proposed `.env` Changes

**Production `.env` was NOT modified in this milestone.** Recommended configuration once the daily quota resets (or upon review):

- **Recommended Primary:** `nvidia/nemotron-3-ultra-550b-a55b:free` (strongest ADK multi-turn tool caller, 1M context, 0 upstream 429s prior to account RPD exhaustion).
- **Recommended Secondary / Comparison Candidate:** `recursive/flint-v1.1:free` (passed all Phase 2 capability tests including `response_format`, 262K context; requires a post-quota-reset 5-scenario ADK run before enabling as fallback).
- **Temporary Status:** Retain `RECON_LLM_FALLBACK_PROVIDERS=` (empty) and `RECON_LLM_ALLOW_PAID_FALLBACK=false` until `recursive/flint-v1.1:free` (or a valid Gemini/Groq key) passes full 5-scenario ADK acceptance. Preserve `gemini-embedding-001` (768 dims).

Proposed `backend/.env` change (pending user review):
```env
RECON_LLM_ROUTING_ENABLED=true
RECON_LLM_PRIMARY_PROVIDER=openrouter
OPENROUTER_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
RECON_LLM_FALLBACK_PROVIDERS=
RECON_LLM_ALLOW_PAID_FALLBACK=false
```

---

## 7. Regression Verification Results

| Check | Scope | Result |
|---|---|---|
| **SQLite Full Suite (`task-2516`)** | `backend/.venv/bin/python -m pytest backend/tests -v` | **`84 passed, 9 skipped in 16.60s`** (9 skipped are PG-only/real-Kafka-only tests) |
| **Frontend Production Build (`task-2516`)** | `npm run build` (`tsc -b && vite build`) | **PASS** (`built in 2.36s`) |
| **Demo DB Preservation (`task-2516`)** | `backend/recon.db` | **PASS** (`recon.db txns: 5`, untouched) |
| **PostgreSQL 16.15 + Real `pgvector` + Real Kafka (`task-2517`)** | `RECON_RUN_KAFKA_TESTS=1` | **`93 passed in 136.39s (0:02:16)`**, `no_leaked_mcp_processes` |

---

## 8. Remaining Limitations
1. OpenRouter's free tier (`is_free_tier: true`) enforces a **50 requests/day** global cap across all `:free` models (`remaining: 0` at end of testing).
2. Post-fix 5-scenario `LIVE_AI_INVESTIGATION` completion with `_EXPLAINABLE_RCA_JSON_SPEC` should be re-verified once the 50 RPD quota resets (or with a non-free-tier key if higher daily volume is needed).
