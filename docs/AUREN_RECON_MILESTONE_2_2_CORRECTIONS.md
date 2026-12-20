# AUREN × RECON — Milestone 2.2: Recovery Context Integrity & Payment State Monotonicity

**Date:** 2026-12-18  
**Scope:** Corrections for `REC-CTX-01` and `PROJ-STATE-01` from `docs/AUREN_RECON_MILESTONE_2_1_ACCEPTANCE_AUDIT.md`.

---

## 1. Finding 1 (`REC-CTX-01`): Reconstruction Context Integrity

### Root Cause
1. In RECON (`backend/app/services/recovery_executor.py`), `_execute_auren_recovery()` previously fell back to `[{"variant_id": payload.get("variant_id", "var_1"), "quantity": 1}]` when `payload.items` was missing, risking reconstruction of an arbitrary SKU/quantity instead of the customer's actual cart.
2. In AUREN (`backend/app/commerce/services/order_service.py`), `order_creation_failed` / `payment.succeeded` outbox payloads did not preserve the complete line-item context (`variant_id`, `sku`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`) and breakdown totals (`subtotal_paise`, `shipping_paise`, `tax_paise`, `amount_paise`).
3. In AUREN (`backend/app/commerce/routers/internal_recovery.py`), `/api/v1/internal/recovery/reconstruct-order` did not validate submitted `unit_price_paise`, `line_total_paise`, and `currency` against authoritative catalog records.

### Code Changes

#### A. AUREN Outbox Payload Preservation
- **File:** `/Users/arun/Documents/Projects/AUREN - ECommerce/backend/app/commerce/services/order_service.py`
- Preserved `outbox_items` (`variant_id`, `sku`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`) alongside `subtotal_paise`, `shipping_paise`, `tax_paise`, and `amount_paise` in `order_creation_failed` and `payment.succeeded` outbox payloads, with zero customer PII.

#### B. RECON Strict Validation & No Fallback
- **File:** `/Users/arun/Documents/E-Commerce Recovery Agent/backend/app/services/recovery_executor.py`
- Removed the `var_1` / `quantity: 1` fallback in `_execute_auren_recovery()`.
- Added `_validate_auren_reconstruction_items()`, which raises `AurenClientError(422, ...)` (causing `execute()` to mark the recovery `FAILED`, record an audit entry, avoid automatic retry, and keep the incident open for manual investigation) when any of the following fail:
  - `items` is missing, not a list, or empty.
  - Any item is missing `variant_id`, has `quantity <= 0`, or is missing `unit_price_paise`.
  - `line_total_paise` is inconsistent with `unit_price_paise * quantity`.
  - Item or payload currency mismatches (`!= INR` or item currency != payload currency).
  - `items_subtotal_paise + shipping_paise + tax_paise != amount_paise` (using integer paise arithmetic).

#### C. AUREN Authoritative Catalog & Price Validation
- **File:** `/Users/arun/Documents/Projects/AUREN - ECommerce/backend/app/commerce/routers/internal_recovery.py`
- Extended `ReconstructItemIn` with `unit_price_paise`, `line_total_paise`, and `currency`.
- Validated that each variant and product are active and `APPROVED`, currency is `INR`, submitted `unit_price_paise` matches authoritative catalog pricing (`409 Conflict` on mismatch), `line_total_paise == unit_price * quantity`, and `amount_paise >= subtotal_paise` (`409 Conflict` on mismatch).
- Captured `variant_sku = variant.sku` before calling `await db.rollback()` on validation/stock errors so `AsyncSession` attribute expiration cannot trigger a `MissingGreenlet` lazy-load failure.

---

## 2. Finding 2 (`PROJ-STATE-01`): Payment State Monotonicity

### Root Cause
In RECON (`backend/app/services/auren_projector.py`), `project_auren_event()` previously overwrote an existing transaction's `payment_status` unconditionally on incoming `payment.succeeded` or `payment.failed` events, allowing late or out-of-order events to regress a confirmed payment state.

### Code Changes
- **File:** `/Users/arun/Documents/E-Commerce Recovery Agent/backend/app/services/auren_projector.py`
- Implemented monotonic payment-state transition handling and `_record_contradictory_payment_evidence()`:

| Current `payment_status` | Incoming Event | Behavior |
|---|---|---|
| `PENDING` | `payment.succeeded` / `payment.failed` | Accepted; transitions to `SUCCEEDED` / `FAILED`. |
| `SUCCEEDED` | `payment.succeeded` | Idempotent; state remains `SUCCEEDED`. |
| `FAILED` | `payment.failed` | Idempotent; state remains `FAILED`. |
| `SUCCEEDED` | `payment.failed` | **Rejected overwrite**; state remains `SUCCEEDED`, both event IDs/envelopes recorded in `contradictory_events`, `requires_reconciliation = True` set, no automatic recovery initiated. |
| `FAILED` | `payment.succeeded` | **Rejected overwrite**; state remains `FAILED`, both event IDs/envelopes recorded in `contradictory_events`, `requires_reconciliation = True` set, no automatic recovery initiated. |

---

## 3. Verification & Test Results

### A. AUREN Backend Suite (with Real Kafka)
- **Command:** `cd "/Users/arun/Documents/Projects/AUREN - ECommerce/backend" && RECON_RUN_KAFKA_TESTS=1 .venv/bin/python -m pytest tests/test_commerce_api.py tests/test_phase1_migrations.py tests/test_milestone1_outbox_kafka.py tests/test_milestone2_internal_recovery.py -v`
- **Result:** `18 passed in 10.81s` (0 failed, 0 skipped).
- **Coverage:** Includes catalog/cart/checkout/migrations/outbox/real Kafka roundtrip + `test_internal_recovery_auth_idempotency_and_safeguards` (mismatched `unit_price_paise` `409` rejection and `order_creation_failed` item preservation without PII).

### B. RECON Full Suite on PostgreSQL 16.15 + Real Apache Kafka
- **Command:** `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v`
- **Result:** `67 passed in 83.99s` (0 failed, 0 skipped).
- **Coverage:** Includes all 10 new tests in `backend/tests/test_milestone2_2_corrections.py` (8 invalid-context parametrizations, valid shipping+items reconstruction, payment-state monotonicity & contradiction handling), Milestone 2 AUREN integration tests, PostgreSQL concurrency tests, real Kafka consumer/producer tests, security/RBAC, synthetic engine, and Indian commerce E2E tests.

### C. RECON Default SQLite Suite, Frontend Build & Demo DB Preservation
- **Command:** `backend/.venv/bin/python -m pytest backend/tests -v && npm run build && backend/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('backend/recon.db'); print('recon.db txns:', c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]); c.close()"`
- **SQLite Test Result:** `58 passed, 9 skipped in 13.26s` (the 9 skipped tests are PostgreSQL-only concurrency tests and real-Kafka-only broker tests, all 9 of which passed in the PostgreSQL + Kafka run above).
- **Frontend Build:** `tsc -b && vite build` succeeded (`✓ built in 2.65s`).
- **`backend/recon.db` Preservation:** Confirmed untouched (`recon.db txns: 5`).

---

## 4. Remaining Limitations
- Single-broker local KRaft Apache Kafka (`127.0.0.1:9092`) and local PostgreSQL 16.15 were used for validation; multi-broker Kafka replication and multi-instance production deployment are not tested here.
- Live Gemini LLM calls remain unverified when no API key is configured; deterministic fallback handles incident investigation in tests.
- Interactive browser UI walkthrough for Milestone 2.2 was not re-run in this milestone (frontend TypeScript compilation and Vite production build passed).
