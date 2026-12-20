# RECON — Milestone 4.13.0: End-to-End Incident Transparency & Human Supervision Audit

**Audit Verdict:** **PARTIAL / GAPS IDENTIFIED** — Core autonomous detection, deterministic/ADK investigation, backend-enforced approval/idempotency, and independent verification are implemented and verified, **but** pre-execution validation transparency, live intermediate investigation visibility, `AuditLog` API/UI exposure, DLQ/notification operator visibility, and automatic UI refresh have concrete P1/P2 gaps.

**Read-Only Confirmation:** No application source code, database schemas, Alembic migrations, or configuration files were modified during this audit.

---

## 1. Executive Assessment

RECON's underlying execution and safety boundaries are strong:
- Financial recovery mutations never execute automatically during Kafka consumption (`_handle_incident_investigation`), correlation deadline expiration (`evaluate_expired_auren_correlations`), or agent investigation (`InvestigationOrchestrator.investigate`).
- Approval (`RecoveryExecutor.approve`), execution (`RecoveryExecutor.execute`), and independent verification (`RecoveryExecutor.verify`) are enforced server-side with PostgreSQL row-level locking (`_lock_recovery`), CSRF/RBAC checks, idempotency keys, and terminal `VERIFIED` state protection.

However, **continuous operator transparency** before and around execution has significant gaps:
1. **Pre-execution safety validations are NOT evaluated or visible before approval/execution (P1)**: All financial and AUREN payload integrity checks (`_validate_auren_reconstruction_items`, currency mismatch, refund bounds, pending-payment guard) run **only** inside `RecoveryExecutor.execute()`. Neither `approve()` nor any API/UI panel evaluates or displays these validation outcomes (`PASS`/`FAIL`/`WARNING`) prior to clicking **Approve** or **Execute**.
2. **Audit history (`AuditLog`) is persisted in DB but NOT exposed via API or UI (P1)**: `AuditLog` rows are written at every stage (`INCIDENT_DETECTED`, `MULTI_AGENT_INVESTIGATION_COMPLETED`, `RECOVERY_APPROVED`, `RECOVERY_EXECUTED`, `INDEPENDENT_VERIFICATION`, etc.), yet no router in `backend/app/api/` exposes them.
3. **No live polling on operational views & internal-only notifications (P1)**: `OverviewPage`, `TransactionsPage`, and `TransactionDetailsPage` lack `refetchInterval` (only manual **Refresh** updates them), and `NotificationRecord` is `INTERNAL_RECORDED_ONLY` (`external_delivery_enabled: false`) with `getSystemNotifications()` unused in UI.
4. **Synchronous single-transaction investigation hides intermediate `OPEN`/`INVESTIGATING` states (P2)**: `create_or_get_unresolved()` and `orchestrator.investigate()` execute in one DB transaction before `db.commit()`, so operators rarely observe `OPEN` or `INVESTIGATING` in real time.

---

## 2. Actual End-to-End Lifecycle Architecture

1. **Autonomous Monitoring & Anomaly Detection**:
   - *Triggers*: `ContinuousMonitorWorker._run_loop()` (`backend/app/services/monitoring_worker.py`) runs every `2.0s`, calling `evaluate_expired_auren_correlations()` (`backend/app/services/auren_projector.py`) and (in SQLite mode) `OutboxService.process_pending_batch()`. In Kafka mode, `ReconKafkaConsumer` (`recon-incident-investigation`) calls `_handle_incident_investigation()` -> `project_auren_event()` or `ReconciliationEngine.reconcile_transaction()`.
   - *Pending vs Failed*: `AnomalyDetector.detect()` (`backend/app/services/anomaly_detector.py`) and `evaluate_expired_auren_correlations()` explicitly keep `PENDING` payments separate from `FAILED` and never classify `PENDING` as `MISSING_ORDER` or reconstruct orders for pending payments.
2. **Timeline & Incident Briefing**:
   - `IncidentService.create_or_get_unresolved()` (`backend/app/services/incident_service.py`) creates `Incident` (`status="OPEN"`) and `AuditLog(action="INCIDENT_DETECTED")`.
   - `IncidentBriefing.tsx` (`src/components/transactions/IncidentBriefing.tsx`) renders `What happened`, `Affected business process`, `Confirmed facts (observed state)` vs `Diagnostic hypothesis (why it happened)`, `Unresolved uncertainties`, and `Lifecycle timeline`.
3. **Evidence Collection & Reconciliation**:
   - `ReconciliationEngine.reconcile_transaction()` (`backend/app/services/reconciliation_engine.py`) matches transactions to orders and records structured `checks` (`payment_provider_verification`, `order_database_verification`, `duplicate_transaction_check`, `amount_currency_matching`).
   - `InvestigationOrchestrator.investigate()` (`backend/app/agents/orchestrator.py`) runs Google ADK / deterministic evidence collection and persists `evidence_json`, `agent_trace_json`, and `rca_json`.
4. **Hypothesis & Investigation Findings**:
   - `ExplainableRCASchema` (`backend/app/agents/orchestrator.py`) stores `primary_hypothesis`, `confidence_evidence_strength`, `analysis_mode` (`DETERMINISTIC_FALLBACK` or live ADK), `missing_evidence`, `knowledge_gaps`, and `retrieval_mode`.
5. **Recovery Plan Generation**:
   - `_ensure_recovery_plan()` (`backend/app/agents/orchestrator.py`) or `_ensure_auren_recovery_target()` (`backend/app/services/auren_projector.py`) creates `Recovery` (`approval_status="PENDING"`, `execution_status="NOT_STARTED"`, `verification_status="PENDING"`) and sets `incident.status = "AWAITING_APPROVAL"` (except `PAYMENT_STATE_CONTRADICTION`, which stays `INVESTIGATING`).
6. **Pre-Execution Validation**:
   - Implemented **only inside** `RecoveryExecutor.execute()` and `RecoveryExecutor._validate_auren_reconstruction_items()` (`backend/app/services/recovery_executor.py`). Not evaluated during plan creation or `approve()`.
7. **Human Approval & Controlled Execution**:
   - `POST /api/recoveries/{recovery_id}/approve` (`recovery:approve`), `POST /api/recoveries/{recovery_id}/reject` (`recovery:reject`), and `POST /api/recoveries/{recovery_id}/execute` (`recovery:execute`) in `backend/app/api/recovery.py`.
   - `ApprovalPanel.tsx` and `RecoveryProgression.tsx` drive confirmation modals and execution.
8. **Independent Verification**:
   - `RecoveryExecutor._verify_locked()` / `_verify_auren_locked()` runs inside `execute()` (and via `POST /api/recoveries/{recovery_id}/verify`), checking DB/AUREN order existence, amount/currency match, and setting `verification_status="VERIFIED"` and `incident.status="RESOLVED"` (or `AWAITING_EXTERNAL_CONFIRMATION` on timeout/external dependency).
9. **Audit History & Reporting**:
   - `AuditLog` (`backend/app/models/audit.py`) persists every lifecycle transition, **but** no API endpoint exposes `AuditLog` rows. `ExecutionReport.tsx` and `RecoveryProgression.tsx` display `Recovery` timestamps/status fields only.

---

## 3. Lifecycle Implementation Matrix

| Lifecycle stage | Implemented | Persisted | API exposed | UI visible | Gap / risk |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1. Monitoring & anomaly detection | **Yes** (`monitoring_worker.py`, `kafka_consumer.py`, `anomaly_detector.py`) | **Yes** (`incidents`, `auren_correlation_states`) | **Yes** (`/api/dashboard/summary`, `/api/incidents`, `/api/transactions`) | **Yes** (`OverviewPage`, `AttentionList`, `TransactionsPage`) | **P1**: No `refetchInterval` auto-polling on Overview/Transactions; requires manual refresh. |
| 2. Timeline & incident briefing | **Yes** (`incident_service.py`, `IncidentBriefing.tsx`) | **Yes** (`incidents.detected_at`, `evidence_json`) | **Yes** (`/api/transactions/{id}`, `/api/incidents/{id}`) | **Yes** (`IncidentBriefing.tsx`) | **P2**: `OPEN` -> `INVESTIGATING` transitions occur in one uncommitted transaction before `investigate()` commits `AWAITING_APPROVAL`. |
| 3. Evidence collection & reconciliation | **Yes** (`reconciliation_engine.py`, `orchestrator.py`) | **Yes** (`incidents.evidence_json`) | **Yes** (`/api/incidents/{id}/evidence`, `/api/transactions/{id}`) | **Partial** (`IncidentBriefing`, collapsed `EvidencePanel`) | **P2**: Detailed `VerificationSummary` & `EvidencePanel` are collapsed under `Technical evidence & agent diagnostics`. |
| 4. Hypothesis & investigation findings | **Yes** (`orchestrator.py`, `ExplainableRCASchema`) | **Yes** (`incidents.rca_json`, `agent_trace_json`) | **Yes** (`/api/transactions/{id}`) | **Yes** (`IncidentBriefing.tsx`) | **Verified**: Clearly separates `CONFIRMED FACTS` from `DIAGNOSTIC HYPOTHESIS` and `DETERMINISTIC_FALLBACK` badge. |
| 5. Recovery plan generation | **Yes** (`_ensure_recovery_plan`, `_ensure_auren_recovery_target`) | **Yes** (`recoveries`) | **Yes** (`/api/recoveries`, `/api/transactions/{id}`) | **Partial** (`RecoveryProgression`, collapsed `RecoveryPlan`) | **P2**: Full `RecoveryPlan` details (`compensation_strategy`, `expected_result`) are inside collapsed technical section. |
| 6. Pre-execution validation | **Partial** (only inside `RecoveryExecutor.execute()`) | **No** (only failures/blocks persisted post-attempt) | **No** (no pre-execution validation endpoint/schema) | **No** (`ApprovalPanel` shows no validation checklist) | **P1**: Operator cannot see `PASS`/`FAIL`/`WARNING` safety checks before approving or executing. |
| 7. Human approval & controlled execution | **Yes** (`RecoveryExecutor.approve/reject/execute`, `api/recovery.py`) | **Yes** (`recoveries`, `audit_logs`, `outbox_events`) | **Yes** (`/api/recoveries/{id}/approve|reject|execute`) | **Yes** (`ApprovalPanel.tsx`, `RecoveryProgression.tsx`) | **P2**: `approve()` does not warn/block if `execute()` preconditions (e.g. missing AUREN `items`) already fail. |
| 8. Independent verification | **Yes** (`_verify_locked`, `_verify_auren_locked`) | **Yes** (`recoveries.verification_status`, `audit_logs`) | **Yes** (`/api/recoveries/{id}/verify`, `/api/transactions/{id}`) | **Partial** (`RecoveryProgression`, `VerificationPanel`) | **P2**: `VerificationPanel` ("Manual verification required before closure") still renders when `execution_report` exists even after backend `VERIFIED` / `RESOLVED`. |
| 9. Audit history & incident reporting | **Partial** (`AuditLog` written in DB) | **Yes** (`audit_logs` table) | **No** (no `/api/audit` or `/api/incidents/{id}/audit` endpoint) | **No** (no `AuditLog` timeline in UI) | **P1**: Operators cannot inspect full immutable `AuditLog` trail from API or UI. |

---

## 4. Incident Visibility Assessment

- **Immediate visibility after detection**: Once `db.commit()` completes in `evaluate_expired_auren_correlations()` or `project_auren_event()`, the incident is queryable via `/api/dashboard/summary` and `/api/incidents`. However, because `OverviewPage.tsx`, `TransactionsPage.tsx`, and `TransactionDetailsPage.tsx` do not configure `refetchInterval`, operators only see newly arrived worker incidents when navigating or clicking **Refresh**.
- **Worker-to-API visibility**: Properly shared via PostgreSQL (`worker_heartbeats` table and `incidents`/`recoveries` tables). Verified in Milestone 4.12.
- **Kafka consumer failures & DLQ events**: `dlq_events_total` is exposed in `/api/system/metrics` (`backend/app/api/system.py`) and `dlq_count` / `failed_count` per consumer group in `/api/system/health`, **but** `OverviewPage.tsx` only displays `Event stream healthy (3/3 groups)` and does not surface DLQ counts or failed consumer events.
- **Notifications**: `_handle_notifications()` (`backend/app/services/kafka_consumer.py`) writes `NotificationRecord(status="RECORDED")`. `/api/system/notifications` explicitly returns `"delivery_mode": "INTERNAL_RECORDED_ONLY", "external_delivery_enabled": false`, and `reconApi.getSystemNotifications()` (`src/api/client.ts:438`) is **not called** by any page or component.

---

## 5. Evidence and Validation Matrix

All pre-execution safety checks currently reside in `RecoveryExecutor.execute()` (`backend/app/services/recovery_executor.py:167-242`) and `RecoveryExecutor._validate_auren_reconstruction_items()` (`lines 379-461`). None are pre-evaluated or exposed in `ApprovalPanel.tsx` before execution.

| Recovery Type | Validation Name | Source (`recovery_executor.py`) | Input Evidence | Outcome Categories Used | Persisted Pre-Exec | API Exposed Pre-Exec | UI Visible Before Approval | Failure Blocks Execution |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **All** | Terminal / Idempotency Guard | `execute()` L172 | `execution_status`, `verification_status` | `PASS` / `NOT APPLICABLE` (idempotent return) | No | No | No | Returns existing `Recovery` |
| **All** | Blocked / Manual Intervention Guard | `execute()` L174 | `execution_status` (`BLOCKED` / `AWAITING_MANUAL_INTERVENTION`) | `PASS` / `FAIL` | Only post-failure | No | Status badge only | **Yes** (`409`) |
| **All** | Backend Approval & TTL Guard | `execute()` L181-193 | `approval_status`, `approval_expires_at` | `PASS` / `FAIL` | Yes (`recoveries`) | Yes (`RecoveryOut`) | Yes (`ApprovalPanel`) | **Yes** (`403`) |
| **All** | Refunded Transaction Guard | `execute()` L203 | `txn.payment_status == "REFUNDED"` | `PASS` / `FAIL` | No | No | No | **Yes** (`409`) |
| `RECONSTRUCT_ORDER` (Local & AUREN) | Pending Payment Guard | `execute()` L207 | `txn.payment_status == "PENDING"` | `PASS` / `FAIL` / `NOT APPLICABLE` | No | No | No | **Yes** (`409`) |
| **Non-`RECONCILE_RECORD`** | Existing Order Currency Match | `execute()` L212-219 | `existing_orders[i].currency` vs `txn.currency` | `PASS` / `FAIL` / `NOT APPLICABLE` | No | No | No | **Yes** (`409`) |
| `RETRY_REFUND` | Refund Amount & Currency Bounds | `execute()` L220-241 | `RefundRecord.refund_amount/currency` vs `txn.amount/currency` | `PASS` / `FAIL` / `NOT APPLICABLE` | No | No | No | **Yes** (`409`) |
| `RECONSTRUCT_ORDER` (AUREN) | Original `items` Context Present | `_validate_auren_reconstruction_items()` L386 | `evidence_json.auren_envelope.payload.items` | `PASS` / `FAIL` | Only on failure (`BLOCKED`) | No | No | **Yes** (`422` -> `AWAITING_MANUAL_INTERVENTION`) |
| `RECONSTRUCT_ORDER` (AUREN) | Envelope Amount == TX Amount (`paise`) | `_validate_auren_reconstruction_items()` L392-405 | `envelope.amount_paise` vs `txn.amount * 100` | `PASS` / `FAIL` | Only on failure | No | No | **Yes** (`422`) |
| `RECONSTRUCT_ORDER` (AUREN) | Per-Item Schema, Line Total & INR Currency | `_validate_auren_reconstruction_items()` L409-443 | `variant_id`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency` | `PASS` / `FAIL` | Only on failure | No | No | **Yes** (`422`) |
| `RECONSTRUCT_ORDER` (AUREN) | Items + Shipping + Tax == Expected Total | `_validate_auren_reconstruction_items()` L445-457 | `items_total_paise`, `shipping_paise`, `tax_paise`, `expected_paise` | `PASS` / `FAIL` | Only on failure | No | No | **Yes** (`422`) |
| `RELEASE_INVENTORY` / `RETRY_SHIPMENT` | Payload Context Validation | `_execute_auren_recovery()` L500-523 | `payload.variant_id`, `requested_quantity` | `NOT CHECKED` (uses fallback `"var_1"` / `1`) | No | No | No | **No** (P2 warning: fallback values used) |

---

## 6. Human-Supervision & Authorisation Assessment

- **Investigation supervision**:
  - `IncidentBriefing.tsx` clearly separates `CONFIRMED FACTS` from `DIAGNOSTIC HYPOTHESIS` and surfaces `Unresolved uncertainties`.
  - Gap: No live polling on operational pages and no intermediate `OPEN`/`INVESTIGATING` commit before `investigate()` finishes.
- **Execution authorisation**:
  - Backend RBAC (`recovery:approve`, `recovery:reject`, `recovery:execute`), CSRF, and `RecoveryExecutor` approval + expiry + idempotency checks are strictly enforced.
  - Gap: `ApprovalPanel.tsx` presents `idempotencyReference` and an optional audit note, **but** does not display pre-execution validation results or warnings before the operator clicks **Approve recovery**.

---

## 7. Frontend UX Assessment

Evaluating `OverviewPage`, `TransactionDetailsPage`, `IncidentBriefing`, `ApprovalPanel`, `VerificationPanel`, and `RecoveryProgression` against the 8 operator questions:
1. **What happened?** — **Clear** (`IncidentBriefing` -> `WHAT HAPPENED`).
2. **Why did it happen?** — **Clear** (`IncidentBriefing` -> `DIAGNOSTIC HYPOTHESIS` with `DETERMINISTIC_FALLBACK` / AI mode badge).
3. **What has RECON checked?** — **Partially hidden**: 4 summary facts are in `IncidentBriefing`, while `VerificationSummary` & `EvidencePanel` are collapsed under `Technical evidence & agent diagnostics`, and pre-execution safety checks are **missing**.
4. **What evidence is missing or uncertain?** — **Clear** (`Unresolved uncertainties` in `IncidentBriefing`).
5. **What is RECON doing now?** — **Partial**: `RecoveryProgression` shows current stage, but pages do not auto-poll for background worker updates.
6. **What does RECON recommend?** — **Clear** (`RecoveryProgression` -> `WHAT THIS CHANGES` / `WHY APPROVAL IS REQUIRED`).
7. **What needs human approval?** — **Clear** (`ApprovalPanel` modal), though missing pre-execution validation summary.
8. **What happened after execution?** — **Partial**: `RecoveryProgression` reaches `VERIFIED` / `RESOLVED`, **but** `VerificationPanel` ("Manual verification required before closure") still renders alongside it, and `AuditLog` entries are not shown.

---

## 8. Prioritised Gap Register

| ID | Severity | Area | Finding & Reference |
| :--- | :--- | :--- | :--- |
| **GAP-413-01** | **P1** | Pre-execution validation transparency | Safety checks in `RecoveryExecutor.execute()` and `_validate_auren_reconstruction_items()` (`backend/app/services/recovery_executor.py`) only run at execution time. No pre-execution validation summary (`PASS`/`FAIL`/`WARNING`) is persisted, returned by API, or shown in `ApprovalPanel.tsx`. |
| **GAP-413-02** | **P1** | Audit history exposure | `AuditLog` (`backend/app/models/audit.py`) records all lifecycle events in PostgreSQL, but no API endpoint in `backend/app/api/` exposes `AuditLog` rows and no UI component renders the incident audit trail. |
| **GAP-413-03** | **P1** | Continuous live visibility | `OverviewPage.tsx`, `TransactionsPage.tsx`, and `TransactionDetailsPage.tsx` have no `refetchInterval`; operators do not see newly detected incidents or worker state updates without manual refresh. |
| **GAP-413-04** | **P1** | Notification & DLQ operator visibility | `_handle_notifications()` (`kafka_consumer.py`) only writes internal `NotificationRecord` rows (`external_delivery_enabled: false`), `getSystemNotifications()` (`src/api/client.ts:438`) is unused in UI, and `OverviewPage.tsx` does not surface `dlq_events_total` / `failed_count`. |
| **GAP-413-05** | **P2** | `RELEASE_INVENTORY` fallback context | `_execute_auren_recovery()` (`recovery_executor.py:504-505`) still falls back to `variant_id or "var_1"` and `requested_quantity or 1` without pre-execution validation. |
| **GAP-413-06** | **P2** | Intermediate investigation state visibility | `create_or_get_unresolved()` and `orchestrator.investigate()` (`kafka_consumer.py:79-85`, `auren_projector.py:173-190`) run in a single transaction before `db.commit()`, skipping observable `OPEN`/`INVESTIGATING` states. |
| **GAP-413-07** | **P2** | Redundant manual `VerificationPanel` | `TransactionDetailsPage.tsx:161-169` renders `VerificationPanel` ("Manual verification required before closure") even after automated backend `VERIFIED` / `RESOLVED`. |
| **GAP-413-08** | **P3** | Collapsed recovery plan details | `RecoveryPlan.tsx` (`compensation_strategy`, `expected_result`) is inside the collapsed technical diagnostics section rather than linked concisely from `RecoveryProgression`. |

---

## 9. Recommended Minimal Implementation Scope for Milestone 4.13.1

1. **Pre-execution validation service & API/UI exposure (GAP-413-01, GAP-413-05)**: Extract a read-only `RecoveryExecutor.evaluate_prechecks(recovery)` helper returning structured checks (`PASS`/`FAIL`/`WARNING`), expose it on `RecoveryOut` (or `GET /api/recoveries/{id}/prechecks`), and render a compact validation checklist inside `ApprovalPanel.tsx` before approval.
2. **Audit log API & timeline UI (GAP-413-02)**: Add `GET /api/incidents/{incident_id}/audit` (permission `incidents:read`) returning `AuditLog` entries and display a concise chronological audit trail on `TransactionDetailsPage.tsx`.
3. **Bounded UI auto-refresh & DLQ/notification banner (GAP-413-03, GAP-413-04)**: Add `refetchInterval: 10_000` (when tab is visible) to `OverviewPage`, `TransactionsPage`, and `TransactionDetailsPage`, and surface `dlq_events_total` / `NotificationRecord` count in `OverviewPage` health strip.
4. **Hide manual `VerificationPanel` when already `VERIFIED` (GAP-413-07)**: Only show `VerificationPanel` when `verification_status` requires manual/external confirmation (`AWAITING_EXTERNAL_CONFIRMATION` / `PENDING`), not when already `VERIFIED`.

---

## 10. Read-Only Confirmation

Confirmed: **Zero** source files, database schemas, migrations, or container configurations were modified during Milestone 4.13.0. Only this audit report (`docs/RECON_MILESTONE_4_13_0_TRANSPARENCY_AUDIT.md`) was created.
