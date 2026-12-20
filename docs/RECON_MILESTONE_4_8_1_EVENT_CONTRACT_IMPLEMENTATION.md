# RECON Milestone 4.8.1 — AUREN Event Contract & Integration Parity

**Status:** Implemented and Verified (SQLite + AUREN suites + Frontend Build)  
**Repositories:**
- AUREN: `/Users/arun/Documents/Projects/AUREN - ECommerce`
- RECON: `/Users/arun/Documents/E-Commerce Recovery Agent`

---

## 1. Phase 1 — Canonical Event Contract (`event_version: "1.0"`)

Defined and enforced in AUREN (`backend/app/commerce/services/outbox_service.py`) and RECON (`backend/app/services/auren_projector.py`, `backend/app/services/kafka_consumer.py`):

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `event_id` | UUID string | Yes | Unique outbox event identifier used for consumer & projector deduplication |
| `event_version` / `schema_version` | string | Yes | `"1.0"` (unknown versions rejected safely) |
| `event_type` | string | Yes | Canonical lifecycle event name |
| `occurred_at` | UTC ISO8601 | Yes | Event creation timestamp |
| `producer` | string | Yes | `"AUREN"` |
| `merchant_reference` | string | Yes | Authoritative order/checkout reference |
| `correlation_id` | string | Yes | End-to-end trace correlation ID |
| `order_id` | string | Optional | AUREN order UUID when applicable |
| `payment_reference` | string | Optional | Payment provider transaction ID (`transaction_id` alias preserved) |
| `amount_paise` | integer | Optional | Non-negative integer amount in paise |
| `currency` | string | Yes | `"INR"` |
| `status` | string | Yes | Canonical lifecycle status (`INITIATED`, `PENDING`, `SUCCEEDED`, `FAILED`, `CONFIRMED`, `CANCELLED`, `RESERVED`, `RELEASED`) |
| `failure_code` | string | Optional | Machine-readable failure code |
| `failure_reason` | string | Optional | Safe failure diagnostic |
| `metadata` | object | Yes | Strictly allowlisted via `ALLOWED_METADATA_KEYS`; zero customer PII (`email`, `phone`, `shipping_address`, `billing_address` excluded) |

### Topic Routing
- `payment.*` -> `recon.transactions.events`
- `order.*`, `inventory.*`, `shipment.*` -> `recon.orders.events`

---

## 2. Phase 2 — AUREN Event Publishing Parity

Updated `outbox_service.py`, `order_service.py`, `schemas/order.py`, and `routers/internal_recovery.py`:
- **`payment.initiated`**: Emitted at checkout payment initiation (atomic on commit, or paired in fault outbox on `payment_failed`, `payment_pending`, `order_creation_failed`).
- **`payment.pending`**: Emitted for `demo_fault="payment_pending"` without creating an order.
- **`payment.succeeded` / `payment.failed`**: Preserved with canonical envelope fields.
- **`order.created`**: Preserved with canonical envelope fields.
- **`order.creation_failed`**: Emitted alongside `payment.succeeded` on `demo_fault="order_creation_failed"` with `items` context and `failure_code="ORDER_PERSISTENCE_FAILED"`.
- **`inventory.reserved`**: Emitted atomically in `place_order()` when variant stock is decremented.
- **`inventory.reservation_failed`**: Preserved with canonical `failure_code` and `failure_reason`.
- **`inventory.released`**: Emitted atomically in `POST /api/v1/internal/recovery/release-inventory`.
- **`shipment.creation_failed`**: Preserved.

---

## 3. Phase 3 — RECON Projection & Consumer Parity

Updated `backend/app/services/auren_projector.py`:
- Added `validate_auren_envelope()` enforcing `event_id`, `event_type`, `event_version == "1.0"`, and `currency == "INR"` before projection.
- Added `event_id` deduplication against `KafkaEvent.event_id` (with `db.flush()` on telemetry insert).
- Added handlers for `payment.initiated` and `payment.pending` (projected as `PENDING`, never `FAILED`, with monotonic protection so late `payment.initiated` cannot regress `SUCCEEDED`/`FAILED`).
- Added `order.creation_failed` handler (never infers payment failure or auto-refunds; creates `MISSING_ORDER` + `RECONSTRUCT_ORDER` target when payment is `SUCCEEDED`, or `ORDER_CREATION_FAILED` otherwise).
- Added `order.cancelled` handler (updates projected `Order.order_status` to `CANCELLED`).
- Added `inventory.reserved` and `inventory.released` handlers (records telemetry and resolves open `INVENTORY_CONFLICT` incidents upon release).
- Preserved `PAYMENT_STATE_CONTRADICTION` detection and existing `validate_event_envelope` version rejection in `kafka_consumer.py`.

---

## 4. Phase 4 — Honest Gap Assessment: AUREN Cancellation & Refunds

Verified by code inspection of `/Users/arun/Documents/Projects/AUREN - ECommerce/backend/app/commerce/`:
- **Customer Order Cancellation (`order.cancelled`)**: AUREN does **not** expose a customer order cancellation service or API endpoint (`cancel` exists only for `manufacturing_order` and `workflow`). `order.cancelled` is supported in the canonical contract and RECON projector for future parity, without fabricating fake customer cancellation mutations in AUREN.
- **Customer Refunds (`refund.*`)**: AUREN has **no** refund service, refund model, or refund API endpoint. No fake `refund.*` events were fabricated.

---

## 5. Verification Summary

- **AUREN Contract & Outbox/Recovery Tests** (`test_milestone1_outbox_kafka.py`, `test_milestone2_internal_recovery.py`, `test_milestone4_8_1_event_contract.py`): **6 passed, 1 skipped** (`test_real_kafka_publish_roundtrip_from_auren` skipped without `RECON_RUN_KAFKA_TESTS=1`).
- **RECON Milestone 4.8.1 & Integration Tests** (`test_milestone_4_8_1_event_contract.py`, `test_auren_integration_milestone2.py`): **5 passed, 1 skipped** (`test_real_kafka_auren_consumer_restart_and_redelivery` skipped without `RECON_RUN_KAFKA_TESTS=1`).
- **RECON Full SQLite Suite** (`PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q`): **97 passed, 9 skipped in 41.38s** (live Kafka/PostgreSQL/LLM tests skipped in default SQLite mode).
- **RECON Frontend Build** (`npm run build`): **Passed** (`tsc -b && vite build`, `✓ built in 6.65s`).
