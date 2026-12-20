# AUREN × RECON — Milestone 2.1: Cross-System Acceptance & Recovery Safety Audit

**Audit Type**: READ-ONLY (no code, schema, migration, configuration, or test modifications were made)  
**Overall Verdict**: **CONDITIONAL PASS**

Milestone 2 delivers strong end-to-end integration across authorization/RBAC, service-to-service token isolation, `X-Idempotency-Key` deduplication, uncertain-timeout handling (`PENDING_CONFIRMATION`), independent read-only verification (`GET /api/v1/internal/recovery/verify/{merchant_reference}`), and out-of-order event projection. Two specific safety refinements are recommended before production hardening (see Section 7).

---

## 1. Authorization & RBAC Findings (**PASS**)

| Check | Status | Code Evidence |
|---|---|---|
| Recovery approval & execution RBAC separation | **PASS** | `POST /api/recoveries/{id}/approve` requires `require_permission("recovery:approve")`; `/execute` and `/verify` require `require_permission("recovery:execute")` (`RECON/backend/app/api/recovery.py:38-115`). `VIEWER` and unauthorized roles receive `403` / `401`. |
| Separate human vs service authentication | **PASS** | RECON human operators authenticate via `HttpOnly` `recon_session` cookie + CSRF (`RECON/backend/app/api/auth.py`). AUREN internal endpoints require `X-Service-Token` verified with `hmac.compare_digest` (`AUREN/backend/app/commerce/routers/internal_recovery.py:67-80`). |
| No approval bypass | **PASS** | `RecoveryExecutor.execute()` (`RECON/backend/app/services/recovery_executor.py:165-180`) locks the recovery row (`FOR UPDATE` on PG) and rejects unapproved or expired recoveries (`403`). |
| Audit completeness | **PASS** | `RECOVERY_APPROVED`, `RECOVERY_REJECTED`, `RECOVERY_EXECUTED`, `RECOVERY_EXECUTION_UNCERTAIN`, `RECOVERY_EXECUTION_FAILED`, and `INDEPENDENT_VERIFICATION` are persisted in `audit_logs`, plus `InternalRecoveryRecord` in AUREN. |

---

## 2. Idempotency & Uncertain Outcomes (**PASS**)

- **Idempotency key preservation**: `Recovery.idempotency_key` (`idem_auren_{incident.id}`) is passed in `X-Idempotency-Key` on every AUREN call (`recovery_executor.py:378, 393, 406`) and persisted in AUREN's `internal_recovery_records` (`internal_recovery.py:102-108`). Duplicate requests return the cached `response_json` with zero duplicate orders, inventory changes, or shipments.
- **Timeout / lost HTTP response**: `AurenTimeoutError` (HTTP 504) sets `execution_status = "PENDING_CONFIRMATION"` and `verification_status = "AWAITING_EXTERNAL_CONFIRMATION"` (`recovery_executor.py:290-310`). Subsequent `RecoveryExecutor.verify()` calls `auren_recovery_client.verify_order(...)` (read-only `GET /verify/{mref}`) and promotes `execution_status = "COMPLETED"` + `verification_status = "VERIFIED"` + `incident.status = "RESOLVED"` if AUREN actually committed the operation (`recovery_executor.py:595-645`).
- **AUREN unavailable (`503`)**: `AurenUnavailableError` persists `FAILED` and raises `503` without corrupting state, allowing safe retry with the same `idempotency_key`.

---

## 3. Order Reconstruction Safety (**CONDITIONAL PASS**)

- **Verified in AUREN (`internal_recovery.py:98-200`)**:
  - Checks `payment_status` (`SUCCEEDED` / `PAID` / `CAPTURED` / `SIMULATED_PAID`, else `409`).
  - Enforces `currency == "INR"` (`409` otherwise).
  - Checks for existing `Order` by `order_number` before creating a new one (`ALREADY_EXISTS`).
  - Validates each `variant_id` + decrements `ProductVariant.stock_quantity >= quantity` atomically (`409` on insufficient stock), uses authoritative DB prices in integer paise, and enqueues `order.created` atomically in the same transaction.
- **Gap Found (`REC-CTX-01` — MEDIUM)**:
  - In `RECON/backend/app/services/recovery_executor.py:365`, if `payload.get("items")` is absent in the `auren_envelope`, `_execute_auren_recovery` falls back to `[{"variant_id": payload.get("variant_id", "var_1"), "quantity": 1}]` instead of rejecting reconstruction when original item context is missing.
  - Meanwhile, AUREN's `order_creation_failed` fault payload (`AUREN/backend/app/commerce/services/order_service.py:295-305`) does not yet attach the cart `items` list to `payment.succeeded`.
  - **Recommendation**: Include `items: [{"variant_id": ..., "quantity": ...}]` in AUREN's checkout `payment.succeeded` payload and reject `RECONSTRUCT_ORDER` in RECON with `409`/`422` if `items` is empty rather than defaulting to `"var_1"`.

---

## 4. Event Projection Consistency (**CONDITIONAL PASS**)

- **Duplicate `event_id`s**: `(consumer_group, event_id)` in `consumer_processed_events` (`RECON/backend/app/services/kafka_consumer.py:294-350`) prevents duplicate processing and preserves idempotency across DLQ replays (`replay_dlq_envelope`).
- **Out-of-order & grace period (`auren_projector.py:224-230, 279-302`)**: `order.created` arriving before `payment.succeeded` creates a `PENDING` placeholder `Transaction` and reconciles cleanly when `payment.succeeded` arrives; `grace_seconds` defers premature `MISSING_ORDER` incidents.
- **`PAYMENT.*` analytics (`kafka_consumer.py:89-90`)**: Increments `transactions_events_total` without double counting.
- **Gap Found (`PROJ-STATE-01` — LOW/MEDIUM)**:
  - In `RECON/backend/app/services/auren_projector.py:210-215`, when `txn` already exists, `txn.payment_status = target_status` unconditionally overwrites `payment_status`. If a late/out-of-order `payment.failed` event arrived *after* `payment.succeeded`, it could regress `SUCCEEDED` to `FAILED`.
  - **Recommendation**: Only allow `PENDING -> SUCCEEDED | FAILED`; reject or log-only if `txn.payment_status == "SUCCEEDED"` and a late `payment.failed` arrives.

---

## 5. Six-Scenario Acceptance Matrix

| Scenario | Result | Evidence |
|---|---|---|
| **A.** Payment succeeded -> order created -> no incident | **PASS** | `test_auren_event_projection_lifecycle_and_analytics` (`RECON/backend/tests/test_auren_integration_milestone2.py`) |
| **B.** Payment succeeded -> order failed -> RECON investigates -> approved -> AUREN reconstructs -> RECON verifies | **PASS*** | `test_auren_external_recovery_and_failure_modes` & `test_internal_recovery_auth_idempotency_and_safeguards` (*subject to `REC-CTX-01` item-context hardening) |
| **C.** Payment failed -> no order reconstruction | **PASS** | `test_auren_event_projection_lifecycle_and_analytics` (`NOTIFY_OR_CLOSE`) & `internal_recovery.py:111-115` (`409` on failed payment) |
| **D.** Inventory reservation failed -> safe recovery / explicit rejection | **PASS** | `test_auren_external_recovery_and_failure_modes` (`RELEASE_INVENTORY` -> `VERIFIED`) & `internal_recovery.py:234-243` (`409` on confirmed order) |
| **E.** Shipment creation failed -> idempotent retry -> independent verification | **PASS** | `test_auren_external_recovery_and_failure_modes` (`RETRY_SHIPMENT` -> `VERIFIED`) & `internal_recovery.py:290-335` |
| **F.** AUREN executes recovery but RECON loses response (timeout) -> verify confirms original op | **PASS** | `test_auren_external_recovery_and_failure_modes` (`504` -> `PENDING_CONFIRMATION` -> `verify()` -> `VERIFIED`) |

---

## 6. Remaining Blockers Before Production

1. Resolve `REC-CTX-01` (include `items` in AUREN checkout `payment.succeeded` outbox payload; reject `RECONSTRUCT_ORDER` in RECON when `items` is missing rather than defaulting to `var_1`).
2. Resolve `PROJ-STATE-01` (prevent late `payment.failed` from regressing an already-`SUCCEEDED` `Transaction`).
3. Production infrastructure prerequisites (multi-broker Kafka `RF=3` + `SASL_SSL`, PostgreSQL for AUREN, real payment gateway adapter replacing `SIMULATED_PAID`).

---

**Confirmation**: No application code, database schemas, migrations, configuration, or tests were modified during this Milestone 2.1 audit.
