# RECON — Task 5.9.1: Production Readiness & Security Audit

## 1. Executive Summary

RECON is currently a **locally validated POC** with strong core financial safety invariants (`RecoveryExecutor` row-level locking, approval expiry, refund cap, currency mismatch blocks, independent verification), durable transactional outbox (`SELECT ... FOR UPDATE SKIP LOCKED`), and PostgreSQL + Kafka consumer idempotency. However, **RECON is NOT production-ready**.

Seven **CRITICAL / HIGH** blockers must be resolved before production deployment:
1. **CRITICAL — No real credential verification or persistent sessions**: `backend/app/api/auth.py` accepts *any* non-empty email/password, stores tokens in process-local `ACTIVE_SESSIONS`, has no token expiry, and breaks across multi-worker/restart deployments.
2. **CRITICAL — Unauthenticated mutating & operational endpoints**: `POST /api/transactions`, `POST /api/transactions/batch`, `POST /api/transactions/scan`, `POST /api/incidents/{id}/investigate`, `POST /api/demo/scenario`, `POST /api/demo/reset`, `POST /api/synthetic/generate`, `POST /api/synthetic/reset`, and read endpoints for transactions/incidents/recoveries/analytics/notifications lack `require_operator` authentication.
3. **CRITICAL — Wildcard CORS with credentials**: `backend/app/main.py` configures `allow_origins=["*"]` with `allow_credentials=True`.
4. **HIGH — Single-broker Kafka without TLS/SASL/ACLs**: Local KRaft broker on `127.0.0.1:9092` uses `replication_factor=1`, plaintext transport, and no ACLs.
5. **HIGH — Frontend token in `localStorage` & no route guards**: `src/context/ReconContext.tsx` stores `recon_auth_session` in `localStorage`, and `src/App.tsx` renders `/app/*` routes without auth guards.
6. **HIGH — No rate limiting, security headers, or brute-force protection**.
7. **HIGH — No external observability stack (metrics/alerts/tracing) or PostgreSQL backup/PITR automation**.

---

## 2. Current Architecture

- **Backend**: Python 3.12, FastAPI (`backend/app/main.py`), SQLAlchemy 2 + Alembic (`backend/alembic/`).
- **Databases**: PostgreSQL 16.15 (`RECON_DATABASE_MODE=postgresql`) and SQLite (`backend/recon.db`, default `DEMO` mode).
- **Event Bus**: Apache Kafka (`aiokafka`) when `RECON_EVENT_BUS_MODE=kafka`, with `KafkaOutboxPublisher` and 3 consumer groups (`recon-incident-investigation`, `recon-analytics`, `recon-notifications`) + `recon.dlq.events`.
- **AI & Orchestration**: Google ADK 5-specialist orchestrator (`backend/app/agents/orchestrator.py`), read-only investigation tools (`backend/app/agents/tools.py`), `ModelGateway` (`backend/app/services/model_gateway.py`) with `DETERMINISTIC_FALLBACK`.
- **Frontend**: React + Vite + TypeScript (`src/`), TanStack Query, React Router.

---

## 3. Authentication & Authorization Findings

### Finding AUTH-01 [CRITICAL]: Arbitrary Password Acceptance & Process-Local `ACTIVE_SESSIONS`
- **Evidence**: `backend/app/api/auth.py` (`login`, `ACTIVE_SESSIONS: dict[str, dict] = {}`, `require_operator`).
- **Impact**: Any non-empty email and password issues a valid operator token with `["recovery:read", "recovery:execute", "recovery:refund_approve"]`. Tokens have no TTL, cannot be revoked across workers, and are lost on restart.
- **Remediation**: Replace `ACTIVE_SESSIONS` with database-backed or Redis-backed opaque session records (with Argon2id/bcrypt password hashing, `expires_at`, `revoked_at`, and `last_seen_at`) or OIDC/SSO integration (e.g., Google Workspace / Okta). Server-side opaque sessions are preferred over stateless JWTs here so compromised operator sessions can be revoked immediately.
- **Dependencies**: User/Operator DB table + Alembic migration.
- **Acceptance Criteria**: Invalid credentials return `401`; expired/revoked tokens return `401`; sessions survive worker restarts and work across multiple FastAPI workers.

### Finding AUTH-02 [CRITICAL]: Unauthenticated Mutating & Sensitive Read Endpoints
- **Evidence**: `backend/app/api/transactions.py` (`/`, `/batch`, `/scan`), `backend/app/api/incidents.py` (`/{id}/investigate`), `backend/app/api/system.py` (`/api/demo/scenario`, `/api/demo/reset`, `/api/system/analytics`, `/api/system/notifications`), `backend/app/api/synthetic.py` (`/generate`, `/reset`), and `GET` endpoints on transactions/incidents/recoveries have no `Depends(require_operator)`.
- **Impact**: Any unauthenticated caller can ingest transactions, trigger scans/investigations, reset demo data, or read financial transaction/incident data.
- **Remediation**: Require `Depends(require_operator)` on all `/api/*` endpoints except `/api/health` and `/api/auth/login`; disable `/api/demo/*` and `/api/synthetic/*` when `RECON_ENVIRONMENT=PRODUCTION`; enforce RBAC permissions (`operator`, `approver`, `admin`).
- **Dependencies**: AUTH-01.
- **Acceptance Criteria**: Unauthenticated requests to any operational endpoint return `401`; non-approver roles receive `403` on `/approve`, `/reject`, `/execute`, `/dlq/*/replay`.

### Finding AUTH-03 [MEDIUM]: No Brute-Force Protection or Rate Limiting
- **Evidence**: `backend/app/api/auth.py` (`POST /api/auth/login`) and `backend/app/main.py` have no rate limiter.
- **Impact**: Unlimited credential-stuffing or API flood attempts.
- **Remediation**: Add edge/reverse-proxy rate limiting (e.g., Nginx/Cloudflare/API Gateway) plus per-IP/account login throttling and account lockout.
- **Acceptance Criteria**: Repeated failed logins return `429 Too Many Requests`.

---

## 4. Secrets & Configuration Findings

### Finding SEC-01 [LOW / GOOD]: No `.env` Secrets Committed & URL Masking Present
- **Evidence**: `ls -la .env* backend/.env*` shows no committed `.env` files; `Settings.safe_database_url()` in `backend/app/config.py` masks passwords as `***`; `model_gateway.py` reads `GEMINI_API_KEY` / `GOOGLE_API_KEY` from env without logging them.
- **Gap [HIGH]**: No production secret manager integration (GCP Secret Manager / AWS Secrets Manager / Vault), and `Settings.environment` defaults to `"DEMO"` with `seed_demo_on_startup: bool = True` (`backend/app/config.py`).
- **Remediation**: Require explicit `RECON_ENVIRONMENT=PRODUCTION` and `RECON_SEED_DEMO_ON_STARTUP=false` in production startup checks (fail-closed if `RECON_DATABASE_MODE=sqlite` or `RECON_EVENT_BUS_MODE=simulated` in `PRODUCTION`). Inject DB, Kafka, and Gemini secrets via cloud Secret Manager.
- **Acceptance Criteria**: App refuses to boot in `PRODUCTION` with SQLite, simulated Kafka, or `seed_demo_on_startup=true`.

---

## 5. PostgreSQL Readiness

### Finding PG-01 [MEDIUM]: Pool & Timeout Configuration
- **Evidence**: `backend/app/database.py` configures `pool_pre_ping=True`, `pool_size=10`, `max_overflow=20`, `pool_recycle=1800`.
- **Gap**: No `pool_timeout` or PostgreSQL `statement_timeout` / `lock_timeout` configured; `Base.metadata.create_all()` runs in `main.py` `lifespan` instead of relying solely on Alembic in production.
- **Remediation**: Set `pool_timeout=10`, PostgreSQL `options="-c statement_timeout=15000 -c lock_timeout=5000"`, `sslmode=require` (TLS in transit), managed encryption at rest, automated daily snapshots + WAL PITR (RPO <= 5 min), and skip `create_all()` in `PRODUCTION` (run `alembic upgrade head` in release step).
- **Acceptance Criteria**: Long-running queries abort cleanly at 15s; `alembic check` passes; PITR restore tested quarterly.

### Finding PG-02 [LOW]: Data Retention & Archival
- **Evidence**: `outbox_events`, `consumer_processed_events`, `application_logs`, and `audit_logs` grow unboundedly.
- **Remediation**: Partition or archive `application_logs` and `outbox_events` (`PUBLISHED` > 30 days) while preserving `audit_logs` and financial records per regulatory retention (e.g., 7+ years for Indian GST/financial audit).

---

## 6. Kafka Readiness

### Finding KFK-01 [HIGH]: Single-Broker Plaintext Local Configuration
- **Evidence**: `backend/app/config.py` defaults (`kafka_bootstrap_servers="127.0.0.1:9092"`, `kafka_replication_factor=1`); `kafka_publisher.py` and `kafka_consumer.py` configure no `security_protocol`, `ssl_context`, or `sasl_*` options.
- **Impact**: Single point of failure; unencrypted plaintext traffic; no broker authentication or topic ACLs.
- **Remediation**: Production requires a >= 3-broker cluster, `replication_factor=3`, `min.insync.replicas=2` (`acks="all"` already set), `security_protocol="SASL_SSL"` with SCRAM-SHA-512 or mTLS, and topic-level ACLs (`recon-publisher` write-only to domain topics; consumer groups read-only + write to `recon.dlq.events`). Configure topic retention (`7d` for domain topics, `30d` for `recon.dlq.events`).
- **Acceptance Criteria**: Cluster survives 1 broker loss without data loss or consumer stall; plaintext connections rejected.

---

## 7. AI & Agent Security

### Finding AI-01 [MEDIUM]: Prompt Injection Exposure via Logs & Transaction Metadata
- **Evidence**: `backend/app/agents/tools.py` (`inspect_application_logs`, `inspect_database_records`) passes raw `ApplicationLog.message` and `Transaction` metadata into `orchestrator.py` -> `ModelGateway.generate_structured()`.
- **Positive Control [VERIFIED]**: Agents have **read-only tools only** (`tools.py`), structured output is validated via `ExplainableRCASchema` (Pydantic), `token_budget` caps prompt length (`4096 * 4` chars), circuit breaker opens after 3 failures (`60s` reset), and agents **cannot** mutate financial records or bypass `RecoveryExecutor`.
- **Remediation**: Sanitize/delimit untrusted log strings in LLM prompts (explicit untrusted-data framing) and strip PII/tokens from `ApplicationLog.message` before persistence.
- **Acceptance Criteria**: Adversarial strings in `ApplicationLog.message` cannot alter `ExplainableRCASchema` fields or trigger unauthorized actions.

---

## 8. Recovery Safety Review

- **Verified Strong Controls (`backend/app/services/recovery_executor.py`)**:
  - `SELECT ... FOR UPDATE` row locking on PostgreSQL (`_lock_recovery`).
  - Backend-enforced `approval_status == "APPROVED"` and `approval_expires_at` TTL check (`30` min default).
  - Replay prevention (`409` on duplicate `approve`/`reject`; idempotent `200` on completed `execute`).
  - Pending payment protection (`409` on `RECONSTRUCT_ORDER` for `PENDING`), refunded payment protection (`409`), currency mismatch block (`409`), and refund amount <= captured amount (`409`).
  - Savepoint rollback on execution failure + independent verification (`_verify_locked`).
- **Gap [MEDIUM]**: `approve()` allows the same operator who triggered or owns a session to approve and execute without optional four-eyes (maker-checker) enforcement for high-value INR refunds.
- **Remediation**: Enforce `approver_identity != executor_identity` (or dual-approval above a configurable INR threshold) in `PRODUCTION`.

---

## 9. Frontend & API Security

### Finding FE-01 [CRITICAL]: Wildcard CORS (`*`) with `allow_credentials=True`
- **Evidence**: `backend/app/main.py` lines 70-76: `allow_origins=["*"]`, `allow_credentials=True`, `allow_methods=["*"]`, `allow_headers=["*"]`.
- **Impact**: Overly permissive cross-origin access; invalid CORS combination if cookies are introduced.
- **Remediation**: Restrict `allow_origins` via `RECON_CORS_ORIGINS` env var to exact frontend origins and explicit methods/headers.

### Finding FE-02 [HIGH]: Token in `localStorage` & Unprotected `/app/*` Routes
- **Evidence**: `src/context/ReconContext.tsx` stores `recon_auth_session` (including `token`) in `localStorage`; `src/App.tsx` has no `<RequireAuth>` wrapper around `/app/*` routes.
- **Remediation**: Move auth tokens to `HttpOnly; Secure; SameSite=Lax` cookies (with CSRF protection) or memory-only token + refresh cookie, and add `<RequireAuth>` route guards on `/app/*`. Add `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Strict-Transport-Security` headers at reverse proxy.

---

## 10. Deployment Architecture Recommendation

For RECON's current maturity, **Kubernetes is NOT recommended** (unnecessary operational overhead for 1 FastAPI service, 1 background worker/consumer process, 1 PostgreSQL DB, and 1 Kafka cluster).

| Component | Recommended Managed-Cloud (Preferred) | Self-Managed Alternative |
|---|---|---|
| Frontend (`dist/`) | Cloud Run / Cloud Storage + Cloud CDN (or Vercel/Cloudflare Pages) | Nginx static serving + TLS |
| FastAPI API | Managed containers (Cloud Run / ECS Fargate), 2+ instances behind HTTPS LB | Systemd / Docker Compose + Nginx |
| Kafka Consumers & Outbox Publisher | Dedicated worker container (`RECON_EVENT_BUS_MODE=kafka`) separate from API | Dedicated systemd/container worker |
| PostgreSQL 16 | Managed Cloud SQL / RDS PostgreSQL (Multi-AZ, automated backups + PITR) | Primary + streaming replica + pgBackRest |
| Apache Kafka | Managed Confluent Cloud / AWS MSK (3 brokers, RF=3, SASL_SSL) | 3-node KRaft cluster |
| Secrets | GCP Secret Manager / AWS Secrets Manager | HashiCorp Vault |

---

## 11. Observability & Operations

- **Logs**: JSON structured logs with `correlation_id`, `transaction_id`, `incident_id`, `consumer_group` shipped to Cloud Logging / Datadog / Loki.
- **Metrics & Alerts**: Export Prometheus/OpenTelemetry metrics for:
  - `kafka_consumer_lag > 100` for > 2 min (HIGH)
  - `outbox_pending > 500` or oldest `PENDING` > 30s (HIGH)
  - `kafka_dlq_events` rate > 0 (MEDIUM/HIGH)
  - `consumer.healthy == False` or `worker_status != "RUNNING"` (CRITICAL)
  - `model_gateway_circuit == "OPEN"` (MEDIUM — deterministic fallback active)
  - `recovery_execution_failed` or `verification_status == "FAILED"` (CRITICAL)

---

## 12. Performance & Resilience Gaps

- **Measured Baseline (from Task 5.8 on local PG 16.15 + single-node Kafka)**:
  - 5-txn atomic ingestion: `33.59 ms`
  - Deterministic reconciliation: `4.94 ms`
  - Kafka outbox publish (5 events, `acks="all"`): `63.81 ms`
  - 3-group consumer processing wait: `200.24 ms`
  - Deterministic investigation: `7.57 ms`
  - Recovery execution + verification: `53.29 ms`
  - Dashboard + Analytics + Notifications APIs: `47.84 ms`
- **Estimated Production Targets (estimates, not yet load-tested)**:
  - Expected throughput: 100–500 TPS sustained; 20–100 concurrent operators; 3–6 partitions per topic; API DB pool `10+20` per instance; **RPO <= 5 minutes** (PostgreSQL PITR + RF=3 Kafka), **RTO <= 15 minutes**.
- **Missing Tests**: Sustained multi-minute soak/load test (500+ TPS), multi-broker failover test, and live Gemini API latency/cost benchmark.

---

## 13. Security Risks Ranked by Severity

1. **CRITICAL**: `AUTH-01` Arbitrary password login + process-local `ACTIVE_SESSIONS` (`backend/app/api/auth.py`)
2. **CRITICAL**: `AUTH-02` Unauthenticated mutating & read APIs (`transactions.py`, `incidents.py`, `system.py`, `synthetic.py`)
3. **CRITICAL**: `FE-01` Wildcard CORS `allow_origins=["*"]` + `allow_credentials=True` (`backend/app/main.py`)
4. **HIGH**: `KFK-01` Single-broker plaintext Kafka without TLS/SASL/ACLs (`config.py`, `kafka_publisher.py`, `kafka_consumer.py`)
5. **HIGH**: `FE-02` Token in `localStorage` + no `/app/*` route guards (`ReconContext.tsx`, `App.tsx`)
6. **HIGH**: `SEC-01` `DEMO` defaults (`seed_demo_on_startup=True`) without production fail-closed guard (`config.py`)
7. **MEDIUM**: `AUTH-03` No rate limiting / brute-force protection; `PG-01` Missing `statement_timeout`/`lock_timeout` & TLS enforcement; `AI-01` Raw log prompt-injection framing; `REC-01` Missing maker-checker dual-control option.
8. **LOW**: `PG-02` Unbounded log/outbox table growth.

---

## 14. Prioritized Implementation Roadmap

1. **Milestone 5.9.2 — Auth, RBAC, CORS & Production Fail-Closed Config**: Persistent operator auth (hashed credentials + DB/Redis sessions + TTL/revocation), `require_operator` + RBAC across all APIs, strict `RECON_CORS_ORIGINS`, `HttpOnly` cookie or hardened session handling, rate limiting, and `PRODUCTION` startup guards.
2. **Milestone 5.9.3 — Managed PostgreSQL & Multi-Broker Kafka Security**: `SASL_SSL` + ACLs + `replication_factor=3` support in `config.py`/`kafka_publisher.py`/`kafka_consumer.py`, PostgreSQL `sslmode=require` + `statement_timeout`/`lock_timeout`, and Alembic-only production migrations.
3. **Milestone 5.9.4 — Observability, Alerting & Load Validation**: OpenTelemetry/Prometheus metrics, structured JSON logging, alert rules, and sustained load + broker-failover testing.

---

## 15. Assumptions & Limitations

- Audit was strictly read-only; no code, database, or Kafka state was modified.
- No live Gemini API calls were made (no key configured); AI latency and prompt-injection resilience under live LLM responses remain unmeasured.
- Throughput and RPO/RTO targets in Section 12 are engineering estimates pending Milestone 5.9.4 load testing.
