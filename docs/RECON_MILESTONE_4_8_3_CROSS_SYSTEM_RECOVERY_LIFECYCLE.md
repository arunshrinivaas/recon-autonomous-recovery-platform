# RECON Milestone 4.8.3 — Cross-System Recovery Lifecycle & Verification Audit

**Audit Decision:** **CONDITIONAL PASS**  
*(All 11 stages of the authorised AUREN recovery lifecycle, live Podman order reconstruction, independent verification, RBAC/approval/idempotency/audit controls, and 10 negative/security scenarios **PASSED**. Marked **CONDITIONAL PASS** due to one architectural finding in Phase 4: the 5-second missing-order grace period suppresses concurrent `payment.succeeded` vs `order.created` races on normal checkouts, whereas genuine silent order loss without `order.creation_failed` relies on `MonitorWorker` periodic scanning rather than an explicit correlation-state table; see Section 5.)*

---

## 1. Phase 1 — Audited Execution Path & Code Architecture

| Stage | Component & Endpoint / Function | Database Transition & Audit |
| :--- | :--- | :--- |
| 1. AUREN fault publication | `order_service.place_order()` (`demo_fault="order_creation_failed"`) | Enqueues `payment.initiated`, `payment.succeeded`, `order.creation_failed` in `commerce_outbox_events`; `AurenKafkaOutboxPublisher` publishes to `recon.transactions.events` / `recon.orders.events` |
| 2. RECON projection | `ReconKafkaConsumer` → `auren_projector.project_auren_event()` | Creates/updates `Transaction` (`SUCCEEDED`, `INR`, `data_origin="AUREN"`) + `KafkaEvent` |
| 3. Incident creation | `IncidentService.create_or_get_unresolved()` + `orchestrator.investigate()` | Creates `Incident(incident_type="MISSING_ORDER", severity="HIGH")`, `AuditLog(INCIDENT_DETECTED, MULTI_AGENT_INVESTIGATION_COMPLETED)` |
| 4. Recovery proposal | `_ensure_auren_recovery_target()` | Creates `Recovery(operation_type="RECONSTRUCT_ORDER", target="auren_commerce_api", approval_status="PENDING", execution_status="NOT_STARTED")`; sets `Incident.status="AWAITING_APPROVAL"` |
| 5. Operator approval | `POST /api/recoveries/{id}/approve` → `RecoveryExecutor.approve()` | Requires `recovery:approve` + CSRF + Origin; `FOR UPDATE` row lock; sets `approval_status="APPROVED"`, `approver_identity`, `approval_expires_at`; writes `AuditLog(RECOVERY_APPROVED)` & `OutboxEvent(RECOVERY_APPROVED)` |
| 6. Recovery execution | `POST /api/recoveries/{id}/execute` → `RecoveryExecutor.execute()` | Requires `recovery:execute`; enforces `APPROVED` state, TTL, non-`PENDING`/non-`REFUNDED`, currency match, item/paise validation (`_validate_auren_reconstruction_items`) |
| 7. AUREN internal API | `AurenRecoveryClient.reconstruct_order()` → `POST /api/v1/internal/recovery/reconstruct-order` | Authenticated via `X-Service-Token` & `X-Idempotency-Key`; creates `Order`, `OrderItem`, decrements `ProductVariant.stock_quantity`, writes `InternalRecoveryRecord` atomically |
| 8. AUREN outcome event | `internal_recovery.reconstruct_order()` | Enqueues `order.created` in `commerce_outbox_events`; published to `recon.orders.events` |
| 9. RECON consumption | `ReconKafkaConsumer` → `project_auren_event()` | Projects `Order` into RECON PostgreSQL |
| 10. Independent verification | `RecoveryExecutor._verify_auren_locked()` → `GET /api/v1/internal/recovery/verify/{mref}` | Verifies `order_exists=true`, `currency="INR"`, `total_paise == expected_paise` |
| 11. Status finalisation | `RecoveryExecutor._verify_auren_locked()` | Sets `verification_status="VERIFIED"`, `execution_status="COMPLETED"`, `incident.status="RESOLVED"`, writes `AuditLog(INDEPENDENT_VERIFICATION)` & `OutboxEvent(RECOVERY_VERIFIED)` |

---

## 2. Phase 2 — Live Podman Authorised Order Reconstruction (Run `c0de808e`)

Executed live across `auren-backend` (`127.0.0.1:18000`), `kafka:9092`, `recon-api` / `recon-worker` (`127.0.0.1:8080`), `auren-ecommerce_postgres_1`, and `e-commercerecoveryagent_postgres_1`:

- **Correlation ID**: `corr-483-p2-c0de808e`
- **Merchant Reference**: `AUR-2026-628877` (`450000` paise = `INR 4500.00`)
- **Before Recovery**:
  - AUREN `orders` count for `AUR-2026-628877`: **`0`**
  - RECON `Transaction`: `auren_pay_auren_6f6693006a86` (`SUCCEEDED`, `INR`)
  - RECON `Incident`: `inc_db025a2fbd86` (`MISSING_ORDER`, `AWAITING_APPROVAL`)
  - RECON `Recovery`: `rec_0ebb928b811d` (`RECONSTRUCT_ORDER`, `PENDING`, `NOT_STARTED`)
- **Approval**: `POST /api/recoveries/rec_0ebb928b811d/approve` → `200 OK`, `approval_status="APPROVED"`, `approver_identity="admin@recon.local"`
- **Execution & Verification**: `POST /api/recoveries/rec_0ebb928b811d/execute` → `200 OK`, `execution_status="COMPLETED"`, `verification_status="VERIFIED"`, `execution_result="AUREN reconstruct-order: RECONSTRUCTED (a75a0356-dd7c-4f0c-8ec3-c5b306728035)"`
- **After Recovery (PostgreSQL Ground Truth)**:
  - AUREN `orders`: `a75a0356-dd7c-4f0c-8ec3-c5b306728035 | AUR-2026-628877 | CONFIRMED | INR | 450000 | 1 item`
  - AUREN `internal_recovery_records`: `RECONSTRUCT_ORDER | idem_inc_db025a2fbd86_reconstruct_order | COMPLETED`
  - RECON `recoveries` & `incidents`: `APPROVED | COMPLETED | VERIFIED | RESOLVED`, `1` projected `Order`, `5` `audit_logs` (`INCIDENT_DETECTED`, `MULTI_AGENT_INVESTIGATION_COMPLETED`, `RECOVERY_APPROVED`, `RECOVERY_EXECUTED`, `INDEPENDENT_VERIFICATION`).

---

## 3. Phase 3 — Negative & Security Scenarios

### Live Podman Checks
- **Duplicate approval** (`POST /api/recoveries/rec_0ebb928b811d/approve`): **409** (`"Recovery already verified."`).
- **Duplicate execution** (`POST /api/recoveries/rec_0ebb928b811d/execute`): **200** idempotent (`COMPLETED / VERIFIED`); zero duplicate orders in AUREN.
- **Invalid service token** (`POST http://127.0.0.1:18000/api/v1/internal/recovery/reconstruct-order` with `X-Service-Token: invalid-token`): **401** (`"Invalid or missing X-Service-Token."`).

### Automated Deterministic Suite (`backend/tests/test_milestone_4_8_3_recovery_lifecycle.py`)
All 10 negative/security scenarios verified (**5 passed in 1.21s**):
1. Unapproved execution rejected (`403`).
2. `VIEWER` role blocked from both `/approve` (`403`) and `/execute` (`403`).
3. Duplicate approval rejected (`409`).
4. Duplicate execution returns idempotent result (`mock_rec.call_count == 1`).
5. Invalid/expired service token (`401`) leaves recovery `FAILED` (not `VERIFIED`).
6. Invalid/missing context or currency mismatch (`422`) blocks recovery (`AWAITING_MANUAL_INTERVENTION` / `BLOCKED`).
7. Amount mismatch (`422`) blocks recovery.
8. AUREN timeout (`504`) sets `PENDING_CONFIRMATION` / `AWAITING_EXTERNAL_CONFIRMATION`; AUREN `503` sets `FAILED`.
9. Kafka interruption does not trigger duplicate reconstruction (idempotent `COMPLETED`/`VERIFIED` guard + AUREN `idempotency_key`).
10. Delayed `order.created` does not falsely close `PAYMENT_STATE_CONTRADICTION`.

---

## 4. Phase 4 — Race & Event-Ordering Evaluation

Evaluated `RECON_AUREN_MISSING_ORDER_GRACE_SECONDS=5` vs `0`:
- **Normal delivery** (`payment.succeeded` then `order.created` within 5s): `payment.succeeded` returns `AWAITING_ORDER_GRACE`; `order.created` projects `Order` and reconciles cleanly with **0** incidents.
- **Reversed delivery** (`order.created` then `payment.succeeded`): `order.created` creates `PENDING` transaction placeholder (`ORDER_PROJECTED_AWAITING_PAYMENT`); `payment.succeeded` transitions `PENDING -> SUCCEEDED` and reconciles (`RECONCILED`, **0** incidents).
- **Duplicate `payment.succeeded` / `order.created`**: Idempotent (`IDEMPOTENT_PAYMENT_STATE`, `DUPLICATE_EVENT_IGNORED`).
- **Architectural Finding**: When `grace_seconds=0`, concurrent `ReconKafkaConsumer` tasks on `recon.transactions.events` and `recon.orders.events` can race (`payment.succeeded` commits `MISSING_ORDER` after `order.created` checks for open incidents). With `grace_seconds=5`, that race is avoided on normal checkouts, and `order.creation_failed` still raises `MISSING_ORDER` immediately. However, if an order silently fails without emitting `order.creation_failed`, `AWAITING_ORDER_GRACE` relies on `MonitorWorker` periodic scanning to flag it after 5s rather than an explicit per-correlation reconciliation deadline table. Implementing a dedicated correlation-state table is recommended as a follow-up hardening item (deferred out of this audit milestone).

---

## 5. Full Test Suite Results

- **Milestone 4.8.3 Lifecycle & Ordering Tests** (`backend/tests/test_milestone_4_8_3_recovery_lifecycle.py`): **5 passed in 1.21s**.
- **RECON Full SQLite Suite** (`PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q`): **102 passed, 9 skipped in 66.36s** (live Kafka/PostgreSQL/LLM tests skipped in default SQLite mode).
- **External LLM Quota**: **0 requests consumed**.
