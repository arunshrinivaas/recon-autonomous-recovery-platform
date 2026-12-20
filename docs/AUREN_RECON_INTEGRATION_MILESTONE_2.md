# AUREN × RECON — Integration Milestone 2: External Event Projection, Controlled Recovery APIs & Cross-System Verification

## 1. Architecture & Event Flow

AUREN and RECON remain two completely independent applications with separate repositories, separate databases, Kafka event transport (`aiokafka`), and authenticated service-to-service recovery APIs:

```
AUREN (:8000, own DB)
  │ 1. Atomic checkout/fulfilment + commerce_outbox_events
  │ 2. AurenKafkaOutboxPublisher -> recon.transactions.events / recon.orders.events
  ▼
Apache Kafka (:9092)
  │ 3. ReconKafkaConsumer (recon-incident-investigation, recon-analytics, recon-notifications)
  ▼
RECON (:8001, own DB)
  │ 4. project_auren_event() -> upserts data_origin="AUREN" Transaction/Order (auren_* namespace)
  │ 5. ReconciliationEngine + IncidentService + ADK Orchestrator (dynamic specialists / fallback)
  │ 6. Operator RBAC Approval -> RecoveryExecutor (target="auren_commerce_api")
  │ 7. AurenRecoveryClient (X-Service-Token + X-Idempotency-Key)
  ▼
AUREN Internal Recovery APIs (/api/v1/internal/recovery/*)
  │ 8. reconstruct-order | release-inventory | retry-shipment (InternalRecoveryRecord idempotency)
  │ 9. GET /verify/{merchant_reference} (read-only) -> RECON marks VERIFIED & RESOLVED
```

---

## 2. Workstreams Implemented

### Workstream 1 — RECON External Event Projection (`RECON`)
- **[auren_projector.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/services/auren_projector.py)**:
  - Projects `payment.succeeded`, `payment.failed`, `order.created`, `inventory.reservation_failed`, and `shipment.creation_failed` with `data_origin="AUREN"`, `is_synthetic=False`, `auren_*` ID namespacing, INR decimal conversion from `amount_paise`, and preserved `auren_envelope` in incident evidence.
  - Handles out-of-order `order.created` before `payment.succeeded` (creates `PENDING` placeholder, resolves automatically when `payment.succeeded` arrives).
  - Supports configurable `RECON_AUREN_MISSING_ORDER_GRACE_SECONDS` before raising `MISSING_ORDER`.
- **[kafka_consumer.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/services/kafka_consumer.py)**: Routes `is_auren_envelope()` events to `project_auren_event()` in `_handle_incident_investigation()` and maps `PAYMENT.*` events to `transactions_events_total` in `_handle_analytics()`.
- **[config.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/config.py)**: Added `RECON_AUREN_API_URL`, `RECON_AUREN_SERVICE_TOKEN`, `RECON_AUREN_REQUEST_TIMEOUT`, and `RECON_AUREN_MISSING_ORDER_GRACE_SECONDS`.

### Workstream 2 — AUREN Internal Recovery APIs (`AUREN`)
- **[outbox.py (model)](file:///Users/arun/Documents/Projects/AUREN%20-%20ECommerce/backend/app/commerce/models/outbox.py)** & **[runner.py](file:///Users/arun/Documents/Projects/AUREN%20-%20ECommerce/backend/app/commerce/migrations/runner.py)**: Added `InternalRecoveryRecord` (`internal_recovery_records`) and migration `026_internal_recovery_idempotency`.
- **[internal_recovery.py](file:///Users/arun/Documents/Projects/AUREN%20-%20ECommerce/backend/app/commerce/routers/internal_recovery.py)** & **[routers/__init__.py](file:///Users/arun/Documents/Projects/AUREN%20-%20ECommerce/backend/app/commerce/routers/__init__.py)**:
  - `POST /api/v1/internal/recovery/reconstruct-order` (requires `X-Service-Token` via `hmac.compare_digest` + `X-Idempotency-Key`; verifies payment success, INR currency, item stock, no duplicate order; emits `order.created` outbox event atomically).
  - `POST /api/v1/internal/recovery/release-inventory` (blocks release for confirmed orders).
  - `POST /api/v1/internal/recovery/retry-shipment` (requires paid order, idempotent if already `SHIPPED`).
  - `GET /api/v1/internal/recovery/verify/{merchant_reference}` (read-only live state verification).

### Workstream 3 — RECON External Recovery Adapter & Verifier (`RECON`)
- **[auren_client.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/services/auren_client.py)**: `AurenRecoveryClient` with `X-Service-Token`, `X-Idempotency-Key`, `X-Correlation-ID`, and distinct `AurenTimeoutError` (504) / `AurenUnavailableError` (503) / `AurenClientError` (4xx).
- **[recovery_executor.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/services/recovery_executor.py)**:
  - Preserves existing local recovery path for synthetic/internal RECON incidents.
  - Dispatches AUREN incidents (`target == "auren_commerce_api"` or `data_origin == "AUREN"`) to `auren_recovery_client`.
  - On `AurenTimeoutError`, persists `execution_status="PENDING_CONFIRMATION"` and `verification_status="AWAITING_EXTERNAL_CONFIRMATION"` without assuming failure; subsequent `verify()` queries AUREN's read-only `/verify/{merchant_reference}` and promotes to `COMPLETED` + `VERIFIED` if AUREN actually executed the recovery.

---

## 3. Test Results (All 16 Scenarios Verified)

| Suite | Command | Result |
|---|---|---|
| **AUREN** (commerce API, migrations 001–026, M1 outbox/Kafka, M2 internal recovery APIs) | `cd "/Users/arun/Documents/Projects/AUREN - ECommerce/backend" && RECON_RUN_KAFKA_TESTS=1 .venv/bin/python -m pytest tests/test_commerce_api.py tests/test_phase1_migrations.py tests/test_milestone1_outbox_kafka.py tests/test_milestone2_internal_recovery.py -v` | **PASS** (`18 passed in 8.10s`) |
| **RECON M2 Integration** (PG 16.15 + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests/test_auren_integration_milestone2.py -v` | **PASS** (`3 passed in 5.59s`) |
| **RECON Full Suite** (PostgreSQL 16.15 + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`57 passed in 78.17s`, 0 failed, 0 skipped) |
| **RECON SQLite Regression** | `backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`48 passed, 9 skipped in 13.52s`) |
| **RECON Frontend Build** | `npm run build` (`tsc -b && vite build`) | **PASS** (`built in 5.71s`) |
| **RECON Demo DB Preservation** | `SELECT COUNT(*) FROM transactions` on `backend/recon.db` | **PASS** (`5` transactions intact) |

---

## 4. Startup Commands (Local Integrated Run)

1. **Kafka** (already running on `127.0.0.1:9092`).
2. **AUREN Backend (`:8000`)**:
   ```bash
   cd "/Users/arun/Documents/Projects/AUREN - ECommerce/backend"
   RECON_KAFKA_ENABLED=true RECON_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 \
   AUREN_DEMO_FAULT_INJECTION_ENABLED=true RECON_SERVICE_TOKEN="dev-auren-recon-secret" \
   .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
   ```
3. **RECON Backend (`:8001`)**:
   ```bash
   cd "/Users/arun/Documents/E-Commerce Recovery Agent"
   RECON_DATABASE_MODE=postgresql RECON_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_baseline_db" \
   RECON_EVENT_BUS_MODE=kafka RECON_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 \
   RECON_AUREN_API_URL="http://127.0.0.1:8000" RECON_AUREN_SERVICE_TOKEN="dev-auren-recon-secret" \
   backend/.venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port 8001
   ```
4. **Frontends**: AUREN Next.js on `:3000` (`npm run dev`), RECON Vite on `:5174` (`npm run dev -- --port 5174`).

---

## 5. Known Limitations & Unresolved Production Risks

1. **Simulated Payments**: AUREN uses simulated payment outcomes (`SIMULATED_PAID`, `SIMULATED_PENDING`), not a live payment gateway.
2. **Local Single-Broker Kafka & SQLite in AUREN**: Validated locally with single-broker KRaft Kafka (`replication_factor=1`, no TLS/SASL) and SQLite in AUREN; production requires multi-broker Kafka (`RF=3`, `SASL_SSL`) and PostgreSQL for AUREN.
3. **Reconstruct Order Item Context**: When `order_creation_failed` occurs on AUREN, RECON's `RECONSTRUCT_ORDER` uses the item payload captured in the event envelope (defaulting to `var_1` in minimal fault payloads unless full item list is included).
