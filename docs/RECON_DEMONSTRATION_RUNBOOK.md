# RECON — Demonstration Runbook

## 1. What RECON Does
RECON is an autonomous e-commerce operations and incident recovery platform. It continuously monitors commerce events from **AUREN** (payments, orders, inventory), detects discrepancies (such as a succeeded payment with no created order), investigates root causes, recommends controlled recovery actions, presents pre-execution safety validations, requires explicit two-step human approval and execution, and independently verifies the target system state before resolving an incident.

## 2. How AUREN and RECON Communicate
- **Independent Applications & Databases**: AUREN (`auren-ecommerce_postgres_1`) and RECON (`e-commercerecoveryagent_postgres_1`) own separate PostgreSQL databases. RECON never writes directly to AUREN's database.
- **Event-Driven Ingestion (AUREN → RECON)**: AUREN persists business mutations and outbox events atomically, then publishes versioned JSON envelopes (`1.0`) to Apache Kafka (`recon.transactions.events`, `recon.orders.events`).
- **Controlled Recovery & Verification (RECON → AUREN)**: After human approval, RECON calls AUREN's authenticated internal APIs (`/api/v1/internal/recovery/reconstruct-order`, `/api/v1/internal/recovery/verify-order`, etc.) with `X-Service-Token`, `X-Idempotency-Key`, and `X-Correlation-ID`.

## 3. Architecture Overview
- **AUREN**: Next.js storefront (`http://127.0.0.1:3000`) + FastAPI commerce backend (`http://127.0.0.1:18000`) + PostgreSQL + Redis.
- **RECON**: React/Vite SPA served by Nginx (`http://127.0.0.1:8080`) + FastAPI API (`recon-api`) + Background Worker (`recon-worker`) + PostgreSQL with `pgvector` + Apache Kafka (KRaft).
- **Shared Network**: `recon-auren-shared` connects `auren-backend`, `auren-frontend`, `e-commercerecoveryagent_kafka_1`, `e-commercerecoveryagent_recon-api_1`, and `e-commercerecoveryagent_recon-worker_1`.

## 4. Roles of Core Components
- **Apache Kafka**: At-least-once event transport across `recon.transactions.events`, `recon.orders.events`, `recon.recoveries.events`, and `recon.dlq.events`, consumed by three groups (`recon-incident-investigation`, `recon-analytics`, `recon-notifications`).
- **PostgreSQL (+ pgvector)**: Authoritative operational store for RECON transactions, incidents, recovery plans, audit logs, outbox events, consumer idempotency, correlation deadlines, and RAG vector/full-text knowledge chunks.
- **Google ADK & Specialist Agents**: Root orchestrator (`recon_root_orchestrator`) coordinates specialist investigators (Log, Database, Kafka, Deployment, RCA & Recovery Planner) to separate confirmed facts from diagnostic hypotheses.
- **Hybrid RAG**: Retrieves relevant historical incidents and operational runbooks using pgvector semantic search + PostgreSQL full-text search (Reciprocal Rank Fusion) or keyword fallback.

## 5. Deterministic Investigation vs Live LLM Investigation
- **Current Demo Mode (`DETERMINISTIC_FALLBACK`)**: When `RECON_LLM_ROUTING_ENABLED=false` or no external LLM API key is configured, RECON uses its deterministic evidence-based investigation engine and labels hypotheses as `DETERMINISTIC_FALLBACK`.
- **Live LLM Mode**: When `RECON_LLM_ROUTING_ENABLED=true` and valid provider credentials are configured, Google ADK routes reasoning to the configured LLM provider. Safety controls (prechecks, approval, idempotency, independent verification) never depend on live AI availability.

## 6. How Incident Detection Works
- `recon-worker` consumes AUREN events from Kafka (`project_auren_event()`) and evaluates expired `AWAITING_ORDER` correlation deadlines (`evaluate_expired_auren_correlations()`).
- Pending payments are kept separate from failed payments and never trigger order reconstruction.
- If `payment.succeeded` arrives and `order.creation_failed` arrives (or the correlation grace deadline expires without `order.created`), RECON raises a `MISSING_ORDER` incident, runs investigation, computes a canonical `evidence_version` SHA-256 fingerprint, and proposes `RECONSTRUCT_ORDER` targeting `auren_commerce_api`.
- If new evidence arrives (e.g. `PENDING → SUCCEEDED`), `refresh_unresolved_incidents_on_evidence_change()` locks the incident row (`SELECT ... FOR UPDATE`), marks the prior diagnosis stale, invalidates any unexecuted approval, and re-investigates.

## 7. How Human Approval and Execution Work (Two-Step Control)
1. **Step 1 — Approve**: Operator inspects `Incident briefing`, `Pre-execution safety validations` (`PASS`/`FAIL`/`WARNING`/`NOT CHECKED`), and clicks **Approve recovery** → **Confirm approval**. Backend records `APPROVED` (bound to `evidence_version` and exact `operation_type`/`target`) with a 30-minute TTL and **does not execute**.
2. **Step 2 — Execute**: Operator reviews the `Approved` state and explicitly clicks **Execute recovery**. Backend acquires a row lock, revalidates approval, expiry, RBAC, CSRF, `evidence_freshness`, and recovery binding, and dispatches the idempotent request to AUREN.

## 8. How Independent Verification Works
- After execution, RECON calls AUREN's `GET /api/v1/internal/recovery/verify-order/{merchant_reference}` to independently confirm order existence, `INR` currency, and exact `total_paise` match.
- Only when verification succeeds does `verification_status` become `VERIFIED` and the incident transition to `RESOLVED`. Timeouts or external unavailability leave the recovery in `PENDING_CONFIRMATION` / `AWAITING_EXTERNAL_CONFIRMATION`.

## 9. Exact Local Podman Startup & Health-Check Commands
```bash
# Start RECON stack (using existing local env without resetting volumes)
podman-compose --env-file .env.podman.local -f compose.yaml up -d

# Check container status
podman ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

# Check RECON readiness and AUREN health
curl -s http://127.0.0.1:8080/api/ready
curl -s http://127.0.0.1:18000/api/v1/health
```

## 10. Exact Browser URLs
- **RECON Sign-In**: `http://127.0.0.1:8080/signin`
- **RECON Overview**: `http://127.0.0.1:8080/app`
- **RECON Incidents**: `http://127.0.0.1:8080/app/transactions?status=awaiting_approval`
- **AUREN Storefront**: `http://127.0.0.1:3000/`

## 11. Repeatable Demonstration Scenario
1. Open `http://127.0.0.1:8080/signin` and sign in with the bootstrap admin (`RECON_BOOTSTRAP_ADMIN_EMAIL` / `RECON_BOOTSTRAP_ADMIN_PASSWORD` in `.env.podman.local`).
2. Leave `OverviewPage` (`http://127.0.0.1:8080/app`) open.
3. Trigger a simulated payment + order-persistence failure in AUREN:
   - `POST http://127.0.0.1:18000/api/v1/cart/items` (`{"variant_id":"<stock_variant_id>","quantity":1}`)
   - `POST http://127.0.0.1:18000/api/v1/checkout` with `"simulate_payment": true, "demo_fault": "order_creation_failed"` and `X-Cart-Session` + `X-Correlation-ID`.
4. Observe the new incident appear automatically on `OverviewPage` within ~10 seconds (auto-polling).
5. Click the incident to open `TransactionDetailsPage`.
6. Review `Incident briefing`, `Pre-execution safety validations`, and `Incident audit timeline`.
7. Click **Approve recovery** → **Confirm approval** (observe `Approved` state, zero execution).
8. Click **Execute recovery** (observe `Recovered` / `RESOLVED` and 6 chronological `SYSTEM` + `HUMAN` audit events).

## 12. Expected UI Results at Each Stage
- **Detection**: Appears in `Requires attention` (`Awaiting approval` badge) within ~10s; `Last updated` timestamp refreshes automatically.
- **Pre-Approval**: `CONFIRMED FACTS` shows `SUCCEEDED (₹4,500.00 INR)` and `Order state: MISSING`; `Target: AUREN Internal Recovery API`; 7 mandatory prechecks `PASS`, `Operator authorization valid` shows `NOT CHECKED`.
- **After Step 1 (Approve)**: Status changes to `Approved`; `APPROVED` stage highlighted; `Recovery state: APPROVED → NOT_STARTED → PENDING`; **Execute recovery** button appears.
- **After Step 2 (Execute)**: Status changes to `Recovered`; all 8 stages (`DETECTED` → `RESOLVED`) filled; manual `VerificationPanel` hides; `Incident audit timeline` shows `RECOVERY_APPROVED`, `RECOVERY_EXECUTED`, `INDEPENDENT_VERIFICATION` (`HUMAN`).

## 13. Safe Cleanup Instructions (Preserving Primary Databases & Volumes)
- Never run `podman-compose down -v` or delete `pg_data` / `kafka_data`.
- To stop containers safely while preserving all data: `podman-compose --env-file .env.podman.local -f compose.yaml stop`.
- To run isolated PG/Kafka tests, create and drop an ephemeral database (`recon_test_*`) as documented in `RECON_MILESTONE_4_13_5_EVIDENCE_INTEGRITY_CONCURRENCY_REPORT.md`.

## 14. Known Limitations & Honest Demonstration Caveats
- **Simulated Payments**: AUREN checkouts use `simulate_payment: true` (`AUREN-SIM`), not a live payment gateway.
- **Deterministic AI Fallback**: Local Podman runs in `DETERMINISTIC_FALLBACK` mode (`ai_available: false`); live LLM calls are not made.
- **Internal Notifications Only**: `Operational notifications` are `INTERNAL_RECORDED_ONLY` (`external_delivery_enabled: false`); no email/SMS/webhook is sent.
- **Single-Host / Bootstrap Admin**: Single Podman host, single Kafka broker, and only `admin@recon.local` is seeded when `RECON_SEED_DEMO_ON_STARTUP=false`.
