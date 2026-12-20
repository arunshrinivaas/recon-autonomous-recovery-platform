# RECON — Milestone 4.7: Operational Readiness & Production Hardening Audit

**Date:** 2026-12-19  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Audit Type:** Read-Only Operational Readiness & Production Hardening Audit (no code, schema, config, or `backend/recon.db` changes made).  
**Overall Verdict:** **CONDITIONAL PASS** (Core transactional, Kafka, recovery-safety, and RBAC foundations are production-grade, but 3 High-severity operational/deployment gaps and 1 external LLM quota blocker must be resolved before multi-worker production AUREN integration).

---

## 1. Application Reliability Findings

### Verified Strengths
- **Lifespan & Graceful Shutdown (`backend/app/main.py:lifespan`)**: Starts `ensure_recon_topics()`, `kafka_publisher.start()`, and `kafka_consumer_manager.start_all()` in `kafka` mode (or `monitor_worker.start()` in `simulated` mode), and cleanly stops consumers before publisher and disposes SQLAlchemy engine pools (`database.engine.dispose()`).
- **Concurrency & Recovery Safety (`backend/app/services/outbox_service.py`, `recovery_executor.py`)**: PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, lease expiration reclamation, row-level recovery locking, terminal `VERIFIED` state protection, and idempotent AUREN client calls are verified by `test_pg_concurrency.py` and `test_kafka_consumer_hardening.py`.
- **Partial AI Preservation (`backend/app/agents/orchestrator.py`)**: Preserves ADK-gathered tool evidence and records `partial_ai_execution` / `incomplete_reason` when falling back to `DETERMINISTIC_FALLBACK`.

### Gaps Identified
1. **[HIGH] Process-Local ADK Session Service (`backend/app/agents/orchestrator.py:42`)**
   - **Evidence**: `_ADK_SESSION_SERVICE = InMemorySessionService()` is process-local.
   - **Operational Impact**: In-flight ADK session state is lost on worker restart; multi-worker deployments cannot share ADK session history. (Mitigated slightly because each `investigate()` creates a single-investigation session, and final evidence/RCA/trace are persisted to PostgreSQL.)
   - **Remediation**: Switch to ADK `DatabaseSessionService` backed by PostgreSQL when `RECON_ENVIRONMENT=PRODUCTION` or document single-investigation ephemerality.
   - **Blocks Production Integration?**: No (if single-shot per investigation), but recommended before multi-turn cross-request resume.

2. **[HIGH] No In-Process Background Kafka/Worker Isolation Under Multi-Worker Uvicorn (`backend/app/main.py:51-61`)**
   - **Evidence**: `lifespan()` starts `kafka_publisher`, `kafka_consumer_manager`, and `monitor_worker` inside every FastAPI worker process.
   - **Operational Impact**: Running `uvicorn --workers N` spawns `N` duplicate outbox publishers and `N` sets of consumers; while Kafka consumer groups rebalance and `SKIP LOCKED` protects outbox claiming, `monitor_worker` / publisher loops contend unnecessarily and rate-limiter/circuit-breaker states diverge per process.
   - **Remediation**: Separate API workers from background consumer/publisher runner (e.g., `RECON_RUN_BACKGROUND_WORKERS=true|false` flag) or run API with `workers=1` + dedicated worker container.
   - **Blocks Production Integration?**: **Yes** for multi-worker deployments.

---

## 2. Security Findings

### Verified Strengths
- **Persistent Operator Auth & RBAC (`backend/app/services/auth_service.py`, `backend/app/api/auth.py`)**: Memory-hard `scrypt` password hashing, DB-backed `OperatorSession` with HMAC-SHA256 token hashing, idle + absolute TTL expiry, account lockout, Origin + CSRF double-submit validation, and strict RBAC (`VIEWER`, `FINANCIAL_OPERATIONS`, `RECOVERY_APPROVER`, `ADMINISTRATOR`).
- **MCP Security (`backend/app/mcp/common.py:structured_error`)**: Scrubs SQLAlchemy SQL/parameters and DB URLs from MCP client errors; read-only DB sessions always roll back.
- **PII & Secret Redaction (`backend/app/services/rag/pii_redactor.py`, `llm_providers.py:redact_secrets`)**: Redacts PII prior to RAG chunking/embedding and strips API keys from error strings.

### Gaps Identified
3. **[HIGH] Process-Local Rate Limiter & Unused `trusted_proxies` (`backend/app/services/auth_service.py:381-407`, `backend/app/api/auth.py:42-45`, `backend/app/config.py:39`)**
   - **Evidence**: `SlidingWindowRateLimiter` stores events in an in-memory `defaultdict(deque)` with `threading.Lock()`. Meanwhile, `Settings.trusted_proxies` (`config.py:39`) is defined but never read in `_client_ip(request)`.
   - **Operational Impact**: (a) Behind a reverse proxy/load balancer, `request.client.host` is the proxy IP, causing all users to share one `login:{ip}` bucket (denial-of-service on login). (b) Across `N` workers/replicas, rate limits multiply by `N` and reset on restart.
   - **Remediation**: Implement `trusted_proxies`-aware `X-Forwarded-For` parsing in `_client_ip()`, and back `rate_limiter` with a PostgreSQL sliding-window table (or unshared single-worker API gateway rate limiting) in `PRODUCTION`.
   - **Blocks Production Integration?**: **Yes** when deployed behind a reverse proxy or with multiple workers.

4. **[MEDIUM] `PRODUCTION` Config Allows Missing AUREN & LLM Credentials at Startup (`backend/app/config.py:157-179`)**
   - **Evidence**: `validate_all_settings()` enforces PostgreSQL, Kafka, CORS, `session_secret`, and `cookie_secure` in `PRODUCTION`, but does not require `RECON_AUREN_API_URL`, `RECON_AUREN_SERVICE_TOKEN`, or an active LLM key.
   - **Operational Impact**: Service boots in `PRODUCTION` and silently fails recovery execution (`AurenUnavailableError`) or falls back to `DETERMINISTIC_FALLBACK` without startup warning.
   - **Remediation**: Require non-empty `RECON_AUREN_API_URL` and `RECON_AUREN_SERVICE_TOKEN` in `PRODUCTION` (when AUREN integration is enabled).
   - **Blocks Production Integration?**: No (fails closed at call time), but recommended before cutover.

---

## 3. Observability Findings

### Verified Strengths
- `/api/system/health` exposes DB health, outbox pending/processed/failed counts, Kafka connectivity, consumer health, worker status, and `model_gateway_circuit`.
- `/api/system/dlq` and `/api/system/analytics` expose DLQ inspection/replay and aggregated operational counters.

### Gaps Identified
5. **[HIGH] `/api/system/health` `ai_mode` Reports Stale Gemini Check (`backend/app/api/system.py:105-109`)**
   - **Evidence**: `ai_mode` checks `os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")` instead of `settings.llm_primary_provider` (`openrouter` / `OPENROUTER_API_KEY`), and omits `provider_circuits`, `provider_cooldowns`, and `daily_usage`.
   - **Operational Impact**: Operators see `ai_mode: "DETERMINISTIC_FALLBACK"` or `"LIVE_AI"` based on the wrong provider key, hiding OpenRouter 429 cooldowns or quota exhaustion.
   - **Remediation**: Update `get_system_health()` to inspect `settings.llm_primary_provider`, active model ID, `model_gateway.provider_circuits`, `provider_cooldowns`, and `daily_usage`.
   - **Blocks Production Integration?**: No, but degrades live incident triage visibility.

6. **[MEDIUM] No Prometheus/OpenTelemetry `/metrics` Endpoint or Structured JSON Log Formatter (`backend/app/main.py:21-24`)**
   - **Evidence**: `logging.basicConfig` uses plain text format; `grep` for Prometheus/OTel endpoints found none; investigation/MCP latencies are persisted in `evidence_json` rather than exported as time-series metrics.
   - **Operational Impact**: External monitoring (Grafana/Alertmanager) cannot scrape incident detection latency, ADK latency, MCP failure rate, or DLQ depth without polling authenticated JSON endpoints.
   - **Remediation**: Add structured JSON logging with `correlation_id` contextvar and a lightweight `/metrics` endpoint (or OpenTelemetry exporter).
   - **Blocks Production Integration?**: No, recommended for production SRE alerting.

---

## 4. Database & Data Integrity Findings

### Verified Strengths
- **Alembic Migrations**: 5 sequential migrations under `backend/alembic/versions/` (`6d1f928e5cbb` -> `56d5b07e696d` -> `87fb9fa17633` -> `aa0a54aa2dad` -> `b4c9d1e2f301`), validated on PostgreSQL 16.15 + `pgvector`.
- **PostgreSQL Pool & Isolation**: `pool_pre_ping=True`, `pool_size=10`, `max_overflow=20`, `pool_recycle=1800`; `PRODUCTION` rejects SQLite (`config.py:158`).

### Gaps Identified
7. **[LOW] No Automated Retention/Archival Policy for `outbox_events`, `kafka_dlq_events`, `operator_sessions`, and `application_logs`**
   - **Evidence**: Tables grow unboundedly; expired `OperatorSession` rows and `PUBLISHED` outbox rows are not pruned by a scheduled job.
   - **Operational Impact**: Gradual table/index bloat over months of production traffic.
   - **Remediation**: Add a bounded retention/cleanup job for expired sessions and old `PUBLISHED` outbox records.
   - **Blocks Production Integration?**: No.

---

## 5. Configuration & Deployment Findings

8. **[HIGH] Missing Containerization & Dependency Lockfile (`backend/requirements.txt`, repo root)**
   - **Evidence**: Repo root has no `Dockerfile`, `docker-compose.yml`, or process supervisor config; `backend/requirements.txt` uses `>=` unpinned ranges for 12 of 13 packages (only `mcp==1.30.0` is pinned).
   - **Operational Impact**: Non-reproducible builds across environments and no standardized production container entrypoint (`alembic upgrade head` -> `uvicorn`).
   - **Remediation**: Pin exact tested package versions (`pip freeze` / lockfile) and add a production `Dockerfile` + `docker-compose.yml` running `alembic upgrade head` before startup.
   - **Blocks Production Integration?**: **Yes** for standardized containerized deployment.

---

## 6. AUREN Integration Readiness

- **Verified Clean Boundary**:
  - `backend/app/services/auren_projector.py` projects AUREN Kafka events (`recon.transactions.events`, `recon.orders.events`) into RECON's own DB without touching AUREN's DB.
  - `backend/app/services/auren_client.py` calls authenticated AUREN `/api/v1/internal/recovery/*` endpoints with `X-Service-Token`, `X-Idempotency-Key`, and `X-Correlation-ID`.
  - `RecoveryExecutor` enforces approval, currency parity, refund caps, contradiction blocks, and independent `verify_order()` checks.
- **External LLM Dependency Note**: OpenRouter's free-tier key (`is_free_tier: true`) has a 50 RPD cap (currently `0` remaining); production AUREN integration requires either a paid/higher-quota OpenRouter key or a validated secondary provider, though RECON's `DETERMINISTIC_FALLBACK` keeps incident detection and recovery safety operational even when LLMs are unavailable.

---

## 7. Safe Regression Verification Results (No External LLM Quota Used)

| Check | Result |
|---|---|
| **SQLite Full Suite (`task-2580`)** | **`84 passed, 9 skipped in 20.14s`** (9 skipped are PG-only/real-Kafka-only tests) |
| **PostgreSQL 16.15 + Real `pgvector` + Real Apache Kafka (`task-2581`)** | **`93 passed in 141.49s (0:02:21)`**, `no_leaked_mcp_processes` |
| **Frontend Production Build (`task-2580`)** | **PASS** (`tsc -b && vite build` in `4.43s`) |
| **Demo DB Preservation (`task-2580`)** | **PASS** (`backend/recon.db` preserved with `5` transactions) |

---

## 8. Conclusion & Prioritized Remediation Sequence

1. **Overall Readiness Assessment**: RECON's core distributed-systems invariants (transactional outbox, PostgreSQL `SKIP LOCKED`, idempotent Kafka consumers/DLQ, RBAC/CSRF, and AUREN recovery safety) are **strong and test-verified**. Operational deployment and multi-worker hardening have concrete, fixable gaps.
2. **Critical / Production-Blocking Gaps**:
   - Multi-worker duplication of background consumers/workers (`main.py:lifespan`).
   - Process-local `SlidingWindowRateLimiter` + unused `trusted_proxies` behind reverse proxies (`auth_service.py`, `auth.py`).
   - Missing `Dockerfile` / deployment manifest and unpinned `requirements.txt`.
3. **Prioritized Remediation Sequence**:
   1. Fix `trusted_proxies` + `_client_ip()` and add PostgreSQL-backed (or worker-safe) rate limiting.
   2. Add `RECON_RUN_BACKGROUND_WORKERS` separation so API replicas scale independently of Kafka consumers/outbox publisher.
   3. Fix `/api/system/health` `ai_mode` & provider telemetry reporting.
   4. Pin `backend/requirements.txt` and add `Dockerfile` + `docker-compose.yml` with `alembic upgrade head`.
   5. Require `RECON_AUREN_API_URL` / `RECON_AUREN_SERVICE_TOKEN` in `PRODUCTION` validation and provision a non-free-tier LLM key for live AI capacity.
4. **Explicit Status**: **CONDITIONAL PASS** (safe for single-worker staging/pilot with `DETERMINISTIC_FALLBACK`; remediate items 1–4 above before multi-worker production AUREN cutover).
