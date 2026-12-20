# RECON — Milestone 4.4.1: Provider Routing Stabilisation

**Date:** 2026-12-18  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Status:** Stabilised on **OpenRouter (`z-ai/glm-5.3:free`)** as active primary provider with Gemini and Groq fallback routing disabled until credentials and live ADK multi-turn tests pass.

---

## 1. Changes Implemented

1. **Active Primary & Disabled Unverified Fallbacks (`backend/app/config.py`, `backend/.env`):**
   - `RECON_LLM_PRIMARY_PROVIDER=openrouter`
   - `RECON_LLM_FALLBACK_PROVIDERS=` (empty by default; Gemini & Groq fallback disabled until verified)
   - `RECON_LLM_ALLOW_PAID_FALLBACK=false` preserved.
2. **Error Classification & Non-Retry on Invalid Credentials (`backend/app/services/llm_providers.py`, `backend/app/services/model_gateway.py`):**
   - Distinct classifications: `MISSING_CREDENTIALS`, `INVALID_CREDENTIALS` (401/403/`API_KEY_INVALID`), `UNSUPPORTED_MODEL` (404/`NOT_FOUND`/`your_selected_*` placeholder), `INVALID_REQUEST` (400/422), `RATE_LIMIT` (429), `TRANSIENT_ERROR` (timeout/5xx).
   - `INVALID_CREDENTIALS` and `UNSUPPORTED_MODEL` set a 300s provider cooldown (`_set_cooldown(..., 300.0)`) and `retriable=False` so invalid credentials are never repeatedly retried.
3. **Telemetry & Embedding Isolation (`backend/app/services/model_gateway.py`, `backend/app/agents/orchestrator.py`):**
   - Added `fallback_status` (`PRIMARY_ONLY` | `FALLBACK_SUCCEEDED` | `DETERMINISTIC_FALLBACK`) to `ModelResponse` and `incident.evidence_json["model_telemetry"]`.
   - `ModelGateway.embed_texts()` remains strictly isolated on `gemini-embedding-001` (`768` dimensions); existing RAG embeddings were not modified or reindexed.
   - Recovery execution, approval controls, MCP servers, and business logic were untouched.
4. **Tests (`backend/tests/test_multi_provider_gateway.py`, `backend/tests/test_phase3_validation.py`):**
   - Verified `Settings().llm_fallback_providers == ""`, cooldown after `INVALID_CREDENTIALS` (zero repeated HTTP 401 calls), and `UNSUPPORTED_MODEL` classification for placeholder models.

---

## 2. Live vs Mocked Verification Results

| Track | Type | Result | Details |
|---|---|---|---|
| **OpenRouter `z-ai/glm-5.3:free` via `ModelGateway`** | **LIVE** | **PASS** | `available=True`, `provider='openrouter'`, `model='z-ai/glm-5.3:free'`, `provenance='LIVE_AI_INVESTIGATION'`, `fallback_status='PRIMARY_ONLY'`, `attempts=1`, `total_tokens=423`, `cost=0`. |
| **Provider routing, 401 cooldown, 429 failover, `UNSUPPORTED_MODEL`, ADK adapter** | **MOCKED** (`test_multi_provider_gateway.py`) | **PASS** | `4 passed in 0.12s`. |
| **PostgreSQL 16.15 + Real `pgvector` + Real Kafka (`task-2235`)** | **INTEGRATION** | **PASS** | **`89 passed in 120.54s (0:02:00)`**; `no_leaked_mcp_processes`. |
| **Default SQLite Suite + Frontend Build + Demo DB (`task-2231`)** | **INTEGRATION** | **PASS** | **`80 passed, 9 skipped in 12.04s`**; `npm run build` (`tsc -b && vite build`) passed in **`2.14s`**; `backend/recon.db` untouched (`5` transactions). |

*Note: Multi-provider live redundancy is not claimed; only OpenRouter (`z-ai/glm-5.3:free`) is currently active for live chat/ADK inference until valid Gemini/Groq credentials and model IDs pass live ADK multi-turn tool tests.*
