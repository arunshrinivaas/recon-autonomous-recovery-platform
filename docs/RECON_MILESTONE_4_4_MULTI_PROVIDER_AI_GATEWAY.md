# RECON — Milestone 4.4: Free-First Multi-Provider AI Gateway

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Acceptance Classification:** **`CONDITIONAL PASS`**  
*(Provider abstraction, routing, quota/paid-fallback controls, embedding isolation, ADK `BaseLlm` adapter, and 1 live ADK multi-turn provider [Gemini `gemini-3.5-flash-lite`] passed; a second live provider for ADK multi-turn tool calling remains incomplete because `OPENROUTER_MODEL=z-ai/glm-5.3:free` did not emit tool calls via ADK and `GROQ_MODEL=your_selected_groq_model_id` returned HTTP 404.)*

---

## 1. Phase 1 — Architecture & Compatibility Audit

- **Google ADK (`2.17.1`):** Agents use `google.adk.models.BaseLlm` (`generate_content_async(llm_request, stream=False)`). `litellm` is not installed (`litellm_installed: False`), so a custom `BaseLlm` adapter (`OpenAICompatibleAdkLlm`) was implemented to bridge OpenAI-compatible chat-completion + tool-calling APIs (OpenRouter, Groq) into ADK `Agent` and `InMemoryRunner`.
- **Direct Generation vs ADK Runner:** `InvestigationOrchestrator.investigate()` uses `ModelGateway.generate_structured()` for Stage 3 RCA synthesis with deterministic fallback, while `OpenAICompatibleAdkLlm` enables native `InMemoryRunner` multi-turn tool calling.
- **Embedding Isolation:** `ModelGateway.embed_texts()` uses `gemini-embedding-001` (`768` dims) independently of chat generation.

---

## 2. Provider Compatibility Matrix

| Provider | Direct `ModelGateway` | ADK `InMemoryRunner` Multi-Turn Tools | Live Result Observed |
|---|---|---|---|
| **Google Gemini** | Supported (`google-genai`) | Supported (native `Gemini` / `google_llm`) | **`LIVE_MODEL_PASS`** on `gemini-3.5-flash-lite` (`tool_calls=['get_kafka_lag_snapshot', 'get_runbook_excerpt']`, `434` tokens, `10,085.6 ms`); `gemini-2.5-flash` returned `404 NOT_FOUND` for new users. |
| **OpenRouter** | Supported (`OpenAICompatibleProviderAdapter`) | Supported via `OpenAICompatibleAdkLlm` (mocked E2E verified) | Direct HTTP `200 OK` on `z-ai/glm-5.3:free`; live ADK `InMemoryRunner` with `z-ai/glm-5.3:free` returned `tool_calls=[]`, `final_text_preview=""` (`1,287.1 ms`). |
| **Groq** | Supported (`OpenAICompatibleProviderAdapter`) | Supported via `OpenAICompatibleAdkLlm` (mocked E2E verified) | Configured `GROQ_MODEL=your_selected_groq_model_id` returned `HTTP 404 Not Found`. |

---

## 3. Files Changed

- **`backend/app/config.py`:** Added `RECON_LLM_ROUTING_ENABLED`, `RECON_LLM_PRIMARY_PROVIDER` (`openrouter`), `RECON_LLM_FALLBACK_PROVIDERS` (`groq,gemini`), `RECON_LLM_ALLOW_PAID_FALLBACK=false`, `RECON_LLM_MAX_REQUESTS_PER_INVESTIGATION=8`, `RECON_LLM_MAX_RETRIES_PER_PROVIDER=1`, `RECON_LLM_TIMEOUT_SECONDS=20.0`, `RECON_LLM_MAX_OUTPUT_TOKENS=2048`, `RECON_LLM_PROVIDER_COOLDOWN_SECONDS=60.0` with startup validation.
- **`backend/app/services/llm_providers.py` (new):** `OpenAICompatibleProviderAdapter` (OpenRouter & Groq), `ProviderCallResult`, `redact_secrets()`, error classification (`AUTH_ERROR`, `INVALID_REQUEST`, `RATE_LIMIT`, `TRANSIENT_ERROR`), and `:free` paid-model detection.
- **`backend/app/services/model_gateway.py`:** Added free-first provider routing, per-provider `CircuitBreaker`, `Retry-After` cooldowns, daily usage tracking, `allow_paid_fallback=False` enforcement, attempt/token/provenance telemetry (`LIVE_AI_INVESTIGATION` vs `DETERMINISTIC_FALLBACK`), and isolated `embed_texts()` on `gemini-embedding-001` (768d).
- **`backend/app/agents/adk_llm_adapter.py` (new):** `OpenAICompatibleAdkLlm(BaseLlm)` supporting ADK tool schemas, `function_call`, `function_response`, and `usage_metadata`.
- **`backend/app/agents/orchestrator.py`:** Persists `model_telemetry` (`provider`, `model`, `provenance`, `token_usage`, `attempts`) into `incident.evidence_json`.
- **`backend/tests/test_multi_provider_gateway.py` (new):** Tests for paid-fallback default, routing/failover/429 cooldown/401 non-retry/redaction, embedding isolation, and ADK `InMemoryRunner` multi-turn tool calling.
- **`backend/tests/test_kafka_consumer_hardening.py`:** Scoped `txn_hv_{run_id}_%` filter in the high-volume wait loop to avoid matching prior messages on shared `recon.transactions.events`.

---

## 4. Direct API, Live ADK Runner & RAG/Embedding Results

- **Live Gemini ADK `InMemoryRunner` (`gemini-3.5-flash-lite`, `task-2139`):**
  - `tool_calls`: `['get_kafka_lag_snapshot', 'get_runbook_excerpt']`
  - `tool_resps`: `['get_kafka_lag_snapshot', 'get_runbook_excerpt']`
  - `usage_total_tokens`: `434`, `live_gemini_latency_ms`: `10085.6`
- **Live Gemini Embedding (`gemini-embedding-001`):** `embed_available: True`, `dims: 768`, `err: None`.
- **Security:** API keys never placed in frontend config, never printed, and scrubbed by `redact_secrets()`; recovery execution remains isolated in `RecoveryExecutor`.

---

## 5. Full Test & Build Results

- **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka (`task-2192`):**
  - Command: `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v && pgrep -fl "backend.app.mcp" || echo "no_leaked_mcp_processes"`
  - Result: **`89 passed in 107.76s (0:01:47)`** (0 failed, 0 skipped); `no_leaked_mcp_processes`.
- **Default SQLite Suite + Frontend Build + Demo DB (`task-2170`):**
  - Result: **`80 passed, 9 skipped in 9.60s`** (the 9 skipped are PostgreSQL-only concurrency and real-Kafka-only tests, all 9 of which passed in `task-2192`); `npm run build` passed in **1.72s**; `backend/recon.db` untouched (`recon.db txns: 5`).

---

## 6. Remaining Limitations

- Configure a valid tool-calling free model on OpenRouter (e.g. `meta-llama/llama-3.3-70b-instruct:free`) and a valid `GROQ_MODEL` (e.g. `llama-3.3-70b-versatile`) in `backend/.env` to promote from `CONDITIONAL PASS` to `PASS` across 2+ live ADK multi-turn providers.
