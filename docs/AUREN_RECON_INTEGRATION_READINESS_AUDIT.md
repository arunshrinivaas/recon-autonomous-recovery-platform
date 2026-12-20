# AUREN × RECON — Integration Readiness Audit (Phase 1)

## 1. Executive Summary

**AUREN** (`/Users/arun/Documents/Projects/AUREN - ECommerce`) and **RECON** (`/Users/arun/Documents/E-Commerce Recovery Agent`) are two independent applications with compatible tech stacks (Python/FastAPI/SQLAlchemy, INR currency, React/TypeScript), **but zero live integration currently exists between them**.

- **AUREN** is a functional Next.js 16.5 + FastAPI (async SQLAlchemy) menswear e-commerce storefront with real cart, catalog, variant stock, bespoke/RTW checkout (`place_order`), and fulfilment transitions. However, its payment step is strictly simulated inside `place_order()` (`payment_status = "SIMULATED_PAID" | "SIMULATED_PENDING"`), it has no `PaymentTransaction` or `Shipment` table, and its commerce router emits **no** outbox or Kafka events.
- **RECON** is a locally validated operational monitoring, multi-agent RCA (Google ADK 5 specialists + deterministic fallback), and controlled recovery platform with PostgreSQL 16.15, real `aiokafka` producer/consumers (`recon.transactions.events`, `recon.orders.events`, `recon.recoveries.events`, `recon.dlq.events`), durable consumer idempotency, and RBAC + HttpOnly cookie auth. However, RECON's `RecoveryExecutor` currently mutates RECON's own local `orders` / `kafka_events` tables rather than dispatching authorized recovery commands to an external commerce API like AUREN.

**Verdict**: Integration is straightforward and achievable for a 6-scenario live demonstration in **~4–6 hours** of focused implementation across AUREN (outbox + `aiokafka` publisher + internal recovery/verification APIs) and RECON (AUREN event adapter + external recovery webhook/API client + verifier).

---

## 2. Current Architecture

```
┌─────────────────────────────────────────┐       ┌──────────────────────────────────────────────┐
│               AUREN (Commerce)          │       │            RECON (Ops & Recovery)            │
│  Next.js 16.5 (:3000) ─► FastAPI (:8000)│       │  React/Vite (:5174) ─► FastAPI (:8000/:8001) │
│  Async SQLAlchemy (SQLite / PG 16)      │       │  Sync SQLAlchemy (SQLite / PG 16.15)          │
│  - Product, ProductVariant (stock)      │       │  - OutboxService, KafkaOutboxPublisher       │
│  - Cart, CartItem, Customer             │  NO   │  - 3 Kafka Consumer Groups (aiokafka)        │
│  - Order, OrderItem (paise, INR)        │ LINK  │  - ADK 5-Specialist Orchestrator + Fallback  │
│  - ManufacturingOrder                   │◄─ ✗ ─►│  - RecoveryExecutor + Independent Verifier   │
│  - Simulated payment inside place_order │       │  - Operator & OperatorSession (scrypt + RBAC)│
└─────────────────────────────────────────┘       └──────────────────────────────────────────────┘
```

### 2.1 AUREN Inventory (Verified in Code)
- **Backend**: `backend/app/main.py` (`create_app()`), `backend/app/commerce/database.py` (`AsyncSessionLocal`, SQLite WAL locally, `postgresql+asyncpg` in `docker-compose.yml`).
- **Models**: `Category`, `Collection`, `Product`, `ProductVariant` (`stock_quantity >= 0`), `Customer`, `Cart`, `CartItem`, `Order` (`order_number` `AUR-YYYY-XXXXXX`, `subtotal_paise`, `shipping_paise`, `tax_paise`, `total_paise`, `currency="INR"`, `payment_status`, `status`), `OrderItem` (`fulfilment_status`), `ManufacturingOrder`, `WardrobeItem`, `Wishlist`.
- **APIs (`/api/v1/*`)**: `catalog`, `cart`, `account`, `checkout` (`POST /api/v1/checkout`, `GET /api/v1/orders/{order_number}`, `POST /api/v1/orders/{order_number}/fulfilment`), `form`, `wardrobe`, `wishlist`, `health`, plus intelligence/stylist/tryon routers.
- **Startup**: `uvicorn app.main:create_app --factory --port 8000` (backend), `npm run dev` / `next start` on `:3000` (frontend), or `docker-compose.yml` (PG 16.4, Redis 7.4, MinIO, backend, frontend).
- **Status**:
  - **Implemented**: Catalog, cart, atomic stock decrement, checkout, order lifecycle, correlation ID middleware (`X-Correlation-ID`).
  - **Simulated**: Payment (`SIMULATED_PAID` / `SIMULATED_PENDING` in `order_service.py`).
  - **Missing**: `PaymentTransaction` model, `Shipment` model, transactional outbox in `commerce`, Kafka publisher, internal recovery/verification APIs for RECON. *(Note: `backend/app/seed_demo.py` and `backend/app/tools/kafka_inspector.py` are legacy disconnected POC files, not part of `app.commerce`.)*

### 2.2 RECON Inventory (Verified in Code)
- **Kafka Topics & Transport**: `recon.transactions.events`, `recon.orders.events`, `recon.recoveries.events`, `recon.dlq.events` (`kafka_topics.py`), `KafkaOutboxPublisher` (`kafka_publisher.py`), `ReconKafkaConsumerManager` (`kafka_consumer.py`) with `recon-incident-investigation`, `recon-analytics`, `recon-notifications`.
- **Event Envelope**: `event_id`, `event_type`, `schema_version` / `event_version` (`"1.0"`), `aggregate_id`, `transaction_id`, `correlation_id`, `occurred_at`, `producer`, `payload`.
- **Investigation & Recovery**: `ReconciliationEngine`, `IncidentService`, `orchestrator` (Google ADK 5 specialists: `log_investigator`, `database_investigator`, `kafka_investigator`, `deployment_investigator`, `rca_recovery_planner` + `DETERMINISTIC_FALLBACK`), `RecoveryExecutor` (`approve`, `reject`, `execute`, `_verify_locked`).
- **Auth & RBAC**: Persistent `Operator` + `OperatorSession` (`scrypt` + `HttpOnly` cookie + CSRF + `Bearer` CLI support), `require_permission(...)` across all operational endpoints.
- **Startup**: `uvicorn backend.app.main:app --port 8001` (use `:8001` when AUREN runs on `:8000`) + `npm run dev -- --port 5174`.

---

## 3. Integration Gap Analysis

| Dimension | Current State | Gap & Required Fix |
|---|---|---|
| **Event Emission (AUREN -> Kafka)** | AUREN `place_order` commits `Order` without outbox or Kafka event. | Add `commerce_outbox_events` table in AUREN + lightweight `aiokafka` publisher publishing `PAYMENT_*`, `ORDER_*`, `INVENTORY_*`, `SHIPMENT_*` events atomically after DB commit. |
| **Schema & Currency Mapping** | AUREN uses **paise** (`int`, e.g., `1154359`); RECON uses `Decimal` **INR** (`11543.59`). | Standardize AUREN event payloads to include `amount_paise` AND `amount_inr` (`Decimal` string `"11543.59"`), `currency: "INR"`, `correlation_id` (`X-Correlation-ID`), `provider_transaction_id`, `merchant_reference` (`order_number`). |
| **RECON Consumer Ingestion** | `_handle_incident_investigation` looks up `db.get(Transaction, txn_id)` — assumes txn already exists in RECON DB! | Extend `_handle_incident_investigation` in RECON to **upsert** incoming external AUREN `Transaction` / `Order` / `RefundRecord` projection records from the Kafka event envelope before running `ReconciliationEngine`! |
| **Duplicate & Ordering Safety** | RECON already enforces `(consumer_group, event_id)` uniqueness & partition key `transaction_id \| aggregate_id`. | AUREN must emit deterministic `event_id` (UUID) and use `correlation_id` / `provider_transaction_id` as Kafka partition key. |
| **Recovery Command Execution (RECON -> AUREN)** | `RecoveryExecutor._apply_mutation()` only mutates RECON's local SQLite/PG `orders` table. | Add `AUREN_RECOVERY_API_URL` + signed HMAC/Bearer service token; `RecoveryExecutor` calls AUREN's controlled `/api/v1/internal/recovery/*` endpoints (with `idempotency_key`), **never** touching AUREN's DB directly. |
| **Independent Verification** | `RecoveryExecutor._verify_locked()` queries only RECON's local DB. | Extend verifier to call AUREN `GET /api/v1/internal/recovery/verify/{reference}` (read-only) to confirm AUREN's actual `Order`, `ProductVariant.stock_quantity`, and fulfilment state before marking `VERIFIED`. |
| **Missing Event / Lag Detection** | RECON detects `MISSING_ORDER` when `Transaction` exists without `Order`. | When AUREN emits `PAYMENT_SUCCEEDED` without `ORDER_CREATED` (fault injection), RECON ingests `Transaction` and immediately detects `MISSING_ORDER`. |

---

## 4. Proposed Event Contracts (AUREN -> Kafka -> RECON)

AUREN publishes to existing RECON topics (`recon.transactions.events`, `recon.orders.events`) using RECON's validated envelope:

```json
{
  "event_id": "evt_auren_9f3c...",
  "event_type": "PAYMENT_SUCCEEDED | PAYMENT_FAILED | ORDER_CREATED | ORDER_PERSIST_FAILED | INVENTORY_RESERVATION_FAILED | SHIPMENT_CREATION_FAILED",
  "schema_version": "1.0",
  "event_version": "1.0",
  "aggregate_id": "AUR-2026-AB12CD",
  "transaction_id": "pay_auren_...",
  "correlation_id": "corr_...",
  "occurred_at": "2026-12-18T14:45:00+00:00",
  "producer": "auren-commerce",
  "payload": {
    "source_system": "AUREN",
    "provider_transaction_id": "pay_auren_...",
    "merchant_reference": "AUR-2026-AB12CD",
    "order_id": "...",
    "customer_id": "...",
    "amount_paise": 1154359,
    "amount": "11543.59",
    "currency": "INR",
    "payment_status": "SUCCEEDED",
    "order_status": "CONFIRMED",
    "sku": "AUR-SHIRT-M",
    "error_code": null
  }
}
```

---

## 5. API Integration Design (RECON -> AUREN)

RECON remains the operator control plane; AUREN exposes **only** explicit, idempotent internal recovery endpoints protected by `X-Service-Token` (or HMAC-SHA256 signature + `X-Idempotency-Key`):

1. `POST /api/v1/internal/recovery/reconstruct-order` — Idempotently creates missing `Order` + `OrderItem` in AUREN from a verified `PAYMENT_SUCCEEDED` payload.
2. `POST /api/v1/internal/recovery/release-inventory` — Idempotently releases stuck variant stock / fabric reservation on failed payment or failed order.
3. `POST /api/v1/internal/recovery/retry-shipment` — Idempotently retries fulfilment/shipment creation for a confirmed paid order.
4. `GET /api/v1/internal/recovery/verify/{merchant_reference}` — Read-only verification endpoint returning AUREN's live `order_status`, `payment_status`, `total_paise`, `fulfilment_status`, and `stock_quantity`.

---

## 6. Six Repeatable Demonstration Scenarios

| # | Scenario | Fault Injection (AUREN / Kafka) | AUREN Events Emitted | RECON Detection & Agents | Recommended Recovery & Approval | AUREN Execution & RECON Verification |
|---|---|---|---|---|---|---|
| 1 | **Payment successful, order missing** | Checkout flag/fault `inject_fault=order_persist_fail` commits payment outbox but skips `Order` insert. | `PAYMENT_SUCCEEDED` (no `ORDER_CREATED`) | `MISSING_ORDER`; `database_investigator`, `log_investigator`, `rca_recovery_planner`. | `RECONSTRUCT_ORDER`; **Human approval required**. | RECON calls `POST .../reconstruct-order`; `GET .../verify/{ref}` confirms `Order` exists with matching INR paise. |
| 2 | **Payment failed** | `simulate_payment=false` / `inject_fault=payment_failed`. | `PAYMENT_FAILED` | `FAILED_PAYMENT`; `database_investigator`, `log_investigator`. | `NOTIFY_OR_CLOSE` (no order created, no refund); **Approval not required** (or rejectable advisory). | No financial mutation; verifier confirms `0` orders created for failed payment. |
| 3 | **Duplicate payment event** | Publisher/fault emits same `PAYMENT_SUCCEEDED` envelope twice (or second ref). | `PAYMENT_SUCCEEDED` (x2) | `(consumer_group, event_id)` deduplicates identical event; distinct ref triggers `DUPLICATE_REFERENCE` (`database_investigator`). | **No auto-refund** unless duplicate capture confirmed; **Human approval required** for any refund. | Verifier confirms single `Order` and no unverified refund. |
| 4 | **Inventory reservation failure** | Checkout requests qty > `stock_quantity` or `inject_fault=inventory_conflict` after payment. | `PAYMENT_SUCCEEDED` + `INVENTORY_RESERVATION_FAILED` | `MISSING_ORDER` / `INVENTORY_CONFLICT`; `database_investigator`, `log_investigator`, `rca_recovery_planner`. | `RELEASE_OR_RECONCILE` / `RECOMMEND_REFUND`; **Human approval required**. | AUREN releases reservation or records refund advisory; verifier checks `stock_quantity >= 0`. |
| 5 | **Kafka consumer lag** | Pause `recon-incident-investigation` consumer or inject burst + `KafkaEvent(lag_count=450)`. | Burst of `ORDER_CREATED` / `PAYMENT_SUCCEEDED` | `kafka_investigator` prioritized; RCA attributes primary cause to consumer lag (not deployment). | `RETRY_DOWNSTREAM` / resume consumer; **Approval required** for replay. | Consumer drains lag (`lag -> 0`); `/api/system/health` & verifier confirm `CONSUMED`. |
| 6 | **Shipment creation failure** | `POST /orders/{num}/fulfilment` with `inject_fault=shipment_fail` emits failure event. | `ORDER_CREATED` + `SHIPMENT_CREATION_FAILED` | `FULFILMENT_FAILURE`; `log_investigator`, `kafka_investigator`, `rca_recovery_planner`. | `RETRY_SHIPMENT`; **Human approval required**. | RECON calls `POST .../retry-shipment`; `GET .../verify/{ref}` confirms `fulfilment_status != FAILED`. |

---

## 7. Security & Deployment Plan

- **Separate Ports & DBs**: AUREN Backend `:8000` (own DB `auren_commerce`), AUREN Frontend `:3000`; RECON Backend `:8001` (own DB `recon`), RECON Frontend `:5174`; shared local KRaft Kafka `:9092`.
- **Service-to-Service Auth**: RECON -> AUREN `/api/v1/internal/recovery/*` authenticated via `RECON_AUREN_SERVICE_TOKEN` (`X-Service-Token` + `X-Idempotency-Key`), separate from operator `HttpOnly` cookie sessions.
- **Data Ownership**: RECON **never** connects to AUREN's database; all cross-system state flows via Kafka events and authenticated AUREN APIs.

---

## 8. Prioritised Implementation Sequence (~4–5 Hours for Demo)

1. **Step 1 (~1.0 hr — AUREN)**: Add `commerce_outbox_events` table, `aiokafka` outbox publisher, and fault-injection flags on `POST /api/v1/checkout` & `fulfilment`.
2. **Step 2 (~1.0 hr — AUREN)**: Implement `/api/v1/internal/recovery/*` (`reconstruct-order`, `release-inventory`, `retry-shipment`, `verify/{ref}`) with `X-Service-Token` + `X-Idempotency-Key`.
3. **Step 3 (~1.0 hr — RECON)**: Update `_handle_incident_investigation` to project/upsert incoming AUREN `Transaction`/`Order` events and detect `INVENTORY_CONFLICT` / `FULFILMENT_FAILURE` cleanly.
4. **Step 4 (~1.0 hr — RECON)**: Wire `RecoveryExecutor` & `_verify_locked` to call AUREN's internal recovery & verify APIs when `source_system == "AUREN"`.
5. **Step 5 (~1.0 hr — E2E Demo)**: Run all 6 live scenarios across AUREN (:3000/:8000) -> Kafka (:9092) -> RECON (:5174/:8001) and verify zero duplicate mutations.
