# RECON Milestone 4.14.4 — AUREN Order Projection Integrity & Final Acceptance Report

**Date:** 2026-12-20  
**Verdict:** **PASS**

---

## 1. Root Cause Investigation

Tracing the 17 missing `order.created` projections from Milestone 4.14.2 (`run_9c3349b5c4`) end-to-end across AUREN outbox, Kafka, and RECON's `recon-incident-investigation` consumer revealed a two-part concurrency defect:

1. **Concurrent Partition Race in `auren_projector.py`:**
   - AUREN publishes `payment.succeeded` to `recon.transactions.events` and `order.created` to `recon.orders.events` within milliseconds of each other.
   - `ReconKafkaConsumer._consume_loop()` dispatches per-partition tasks concurrently via `asyncio.to_thread(self._execute_db_tx, ...)`.
   - When `payment.succeeded` and `order.created` for the same `merchant_reference` ran concurrently, both checked `SELECT ...` -> `None` and raced to `INSERT` into `auren_correlation_states` (`merchant_reference` unique index) or `transactions` (`provider_transaction_id` unique index), causing one thread to raise `sqlalchemy.exc.IntegrityError`.
2. **Premature `IntegrityError` Swallow in `kafka_consumer.py`:**
   - In `ReconKafkaConsumer._execute_db_tx()`, `except IntegrityError:` wrapped `self.handler(db, envelope)`, rolled back the entire transaction (including `ConsumerProcessedEvent`), returned `"DUPLICATE"`, and allowed `process_message()` to commit the Kafka offset (`msg.offset + 1`).
   - As a result, `recon-analytics` and `recon-notifications` recorded those 17 `order.created` events as `COMPLETED`, while `recon-incident-investigation` silently dropped them without retry or DLQ routing.

---

## 2. Implemented Fixes

1. **`backend/app/services/kafka_consumer.py` (`_execute_db_tx`):**
   - Removed `except IntegrityError: db.rollback(); return "DUPLICATE"` around `self.handler(db, envelope)`.
   - `ConsumerProcessedEvent` uniqueness on `db.flush()` continues to deduplicate replay/duplicate `event_id`s before handler execution; any `IntegrityError` raised by `self.handler` now rolls back and re-raises into the bounded retry / DLQ loop without committing the Kafka offset.
2. **`backend/app/services/auren_projector.py`:**
   - Added `_get_or_create_auren_transaction()` using `with db.begin_nested():` savepoints around `Transaction` inserts, falling back to `SELECT` on `IntegrityError`.
   - Made `_upsert_correlation_state()` and `Order` creation in `order.created` savepoint-safe (`with db.begin_nested():`) on `IntegrityError`.

---

## 3. Historical Replay & Verification (`run_9c3349b5c4`)

- Replayed all `17` affected `order.created` outbox envelopes from AUREN `commerce_outbox_events` through `project_auren_event(..., topic="recon.orders.events")` (`Total replayed: 17`, all `ORDER_PROJECTED`).
- **Order Count Parity (`run_9c3349b5c4`):** `1,344` orders in AUREN `auren_commerce` == `1,344` orders in RECON `orders`.
- **Incident Reconciliation (`run_9c3349b5c4`):** `18` `MISSING_ORDER` incidents `RESOLVED` (`1` reconstructed + `17` replayed); `2` genuine `order_creation_failed` incidents (`AUR-2026-A4BF2A`, `AUR-2026-AE2643`) remained `AWAITING_APPROVAL`.

---

## 4. Automated Verification Results

| Check | Command | Result |
|---|---|---|
| **M4.14.4 Order Projection & Retry Tests** | `PYTHONPATH=. backend/.venv/bin/pytest backend/tests/test_auren_order_projection_m414_4.py -q` | **3 passed** (0 failed) |
| **Full RECON Backend Suite** | `PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q` | **129 passed, 9 skipped** (0 failed) |
| **RECON Frontend Build** | `npm run build` | **Succeeded** (`vite build` exit 0) |

---

## 5. Fresh 10-Minute Live Podman Demonstration (`run_c9ef42ae11`)

- **Run ID:** `run_c9ef42ae11`
- **Status / Duration:** `COMPLETED`, `600.4s` (`2026-12-20T15:56:14.759763+00:00` to `2026-12-20T16:06:15.192446+00:00`; `remaining_seconds: 0.0`)
- **Transactions / Faults:** `1,321` transactions generated (`1,313` successful checkouts), `10 / 10` faults injected, `0` `stock_cart_errors`, `0` `errors_count`
- **Cross-System Parity:**
  - AUREN `auren_commerce.orders` (`>= 15:56:14`): **`1,315`** (`1,313` checkouts + `2` reconstructed)
  - RECON `orders` (`>= 15:56:14`): **`1,315`** (exact 1:1 parity)
  - RECON `transactions` (`demo-run_c9ef42ae11-%`): **`1,321`** == `transactions_generated` (`1,321`)
  - RECON `kafka_events`: **`5,272`** == `events_consumed` (`5,272`)
  - AUREN `commerce_outbox_events`: all `PUBLISHED` (`0` pending/failed)
- **Incident Accuracy (Zero False Positives):**
  - `incidents_detected: 6` (`MISSING_ORDER: 3`, `INVENTORY_CONFLICT: 2`, `UNKNOWN_STATE: 1`) — **0 false-positive `MISSING_ORDER` incidents** out of `1,313` successful checkouts.
- **Controlled Recovery & Safety:**
  - `2` safe `RECONSTRUCT_ORDER` recoveries (`rec_8be1659b5e2d` for `AUR-2026-066CD0` and `rec_8dd1075562e4` for `AUR-2026-CF35F1`) were manually approved, separately executed, and independently `VERIFIED` (`RESOLVED`).
  - `rec_ade89b90ef5a` (`AUR-2026-443A6D`) was protected by RECON's evidence-freshness guard (`409 Conflict: Underlying evidence changed`) rather than allowing stale approval.
- **UI & Audit:** `ui_report_loaded: true`, `console_errors: []`, `audit_events_recorded: 26` (`live_run_audit_logs: 26`), worker `HEALTHY` (`3/3` Kafka consumer groups).
