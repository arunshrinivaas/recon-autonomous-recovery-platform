# RECON × AUREN — Milestone 2.3: Recovery State Semantics & Final Acceptance Audit

**Audit Type:** Read-Only Architecture & Safety Audit  
**Repository Audited:** `/Users/arun/Documents/E-Commerce Recovery Agent` (with cross-system verification against AUREN `internal_recovery.py`)  
**Date:** 2026-12-18  
**Confirmation:** **No application code, schemas, configuration, or tests were modified during this audit.**

---

## Overall Verdict: **CONDITIONAL PASS**

Core cross-system safety invariants—idempotent order reconstruction, authoritative AUREN catalog/price/inventory validation, human approval enforcement, timeout uncertainty handling (`PENDING_CONFIRMATION`), and monotonic payment-state projection (`SUCCEEDED <-> FAILED` non-overwrite)—are **implemented and verified**.

The verdict is **CONDITIONAL PASS** rather than unconditional PASS due to four bounded state-semantics and investigation-wiring gaps documented below (none of which allow duplicate orders or unapproved mutations, but which affect state precision, verification immutability, UI status fidelity, and manual investigation ergonomics).

---

## 1. Recovery Lifecycle Semantics Assessment

### 1.1 State Representation (`backend/app/models/recovery.py`)
RECON models recovery state across three orthogonal columns on `Recovery` (`backend/app/models/recovery.py:30-33`) plus `Incident.status` (`backend/app/services/incident_service.py:14`):

| Expected Concept | RECON Representation | Location |
|---|---|---|
| `PROPOSED` / `PENDING_APPROVAL` | `approval_status="PENDING"`, `execution_status="NOT_STARTED"` (`Incident.status="AWAITING_APPROVAL"`) | `models/recovery.py:30-32`, `auren_projector.py:139-144` |
| `APPROVED` | `approval_status="APPROVED"` (with `approved_at`, `approval_expires_at`, `approver_identity`) | `recovery_executor.py:90-94` |
| `EXECUTING` | `execution_status="EXECUTING"` | `recovery_executor.py:237` |
| `PENDING_CONFIRMATION` | `execution_status="PENDING_CONFIRMATION"`, `verification_status="AWAITING_EXTERNAL_CONFIRMATION"` | `recovery_executor.py:286-287` |
| `COMPLETED` | `execution_status="COMPLETED"` | `recovery_executor.py:249` |
| `VERIFIED` | `verification_status="VERIFIED"` (`Incident.status="RESOLVED"`) | `recovery_executor.py:655-656, 723-725` |
| `REJECTED` | `approval_status="REJECTED"`, `execution_status="CANCELLED"`, `Incident.status="REJECTED"` | `recovery_executor.py:131-140` |
| `FAILED` | `execution_status="FAILED"`, `verification_status="FAILED"` | `recovery_executor.py:308, 329, 651, 720` |
| `AWAITING_MANUAL_INTERVENTION` | **Not modeled** as a distinct status on `Recovery` or `Incident` | — |

### 1.2 Lifecycle Invariant Checks

1. **Invalid / missing reconstruction context representation & retryability — PARTIAL GAP**
   - In `RecoveryExecutor._validate_auren_reconstruction_items()` (`backend/app/services/recovery_executor.py:348-430`), missing/empty `items`, missing `variant_id`, invalid `quantity`, missing `unit_price_paise`, `line_total_paise` mismatch, `INR` currency mismatch, or paise total mismatch raises `AurenClientError(422, ...)`.
   - `execute()` catches `AurenClientError` (`recovery_executor.py:307-325`), sets `recovery.execution_status = "FAILED"`, records `RECOVERY_EXECUTION_FAILED` in `AuditLog`, and keeps the parent `Incident` open (`AWAITING_APPROVAL` / `OPEN`).
   - **Gap:** Invalid reconstruction context is recorded as `execution_status = "FAILED"` with `approval_status = "APPROVED"` rather than a distinct `BLOCKED` or `AWAITING_MANUAL_INTERVENTION` state. While RECON has no automatic retry loop for `FAILED` recoveries, `execute()` (`recovery_executor.py:168-175`) only short-circuits on `execution_status == "COMPLETED"` and does not block re-invoking `POST /api/recoveries/{id}/execute` when `execution_status == "FAILED"`.

2. **Rejected recovery cannot be approved or executed without a new plan — PASS**
   - `approve()` (`recovery_executor.py:84-85`) raises `409 Conflict` if `approval_status == "REJECTED"`.
   - `reject()` (`recovery_executor.py:131-141`) sets `approval_status = "REJECTED"`, `execution_status = "CANCELLED"`, and `incident.status = "REJECTED"`.
   - `execute()` (`recovery_executor.py:172-175`) raises `403 Forbidden` whenever `approval_status != "APPROVED"`.

3. **Timeout after execution remains pending until verification — PASS**
   - `AurenTimeoutError` (`recovery_executor.py:284-305`) sets `execution_status = "PENDING_CONFIRMATION"`, `verification_status = "AWAITING_EXTERNAL_CONFIRMATION"`, records `RECOVERY_EXECUTION_UNCERTAIN` in `AuditLog`, commits, and raises `504`.

4. **Completed operation is not automatically considered verified — PASS**
   - `execute()` sets `execution_status = "COMPLETED"` (`recovery_executor.py:249`) and delegates to `_verify_locked()` (`recovery_executor.py:282`).
   - `_verify_auren_locked()` (`recovery_executor.py:681-761`) performs a read-only `GET /api/v1/internal/recovery/verify/{merchant_reference}` call; if AUREN is unreachable/errors, `verification_status` becomes `AWAITING_EXTERNAL_CONFIRMATION` (never `VERIFIED`).

5. **Verified operation cannot regress to an earlier state — GAP**
   - `verify()` (`recovery_executor.py:591-600`) and `_verify_locked()` / `_verify_auren_locked()` (`recovery_executor.py:602-761`) **do not** check whether `recovery.verification_status == "VERIFIED"` before re-running verification. Re-calling `POST /api/recoveries/{id}/verify` on an already `VERIFIED` recovery when AUREN is temporarily unreachable would overwrite `VERIFIED` with `AWAITING_EXTERNAL_CONFIRMATION` (`recovery_executor.py:694`).

6. **Every transition has an audit record — PASS**
   - `AuditLog` entries are written atomically for `INCIDENT_DETECTED` (`incident_service.py:68`), `INCIDENT_INVESTIGATED` (`incident_service.py:103`), `RECOVERY_APPROVED` (`recovery_executor.py:101`), `RECOVERY_REJECTED` (`recovery_executor.py:148`), `RECOVERY_EXECUTED` (`recovery_executor.py:269`), `RECOVERY_EXECUTION_UNCERTAIN` (`recovery_executor.py:297`), `RECOVERY_EXECUTION_FAILED` (`recovery_executor.py:317, 338`), `INDEPENDENT_VERIFICATION` (`recovery_executor.py:671, 753`), and `INDEPENDENT_VERIFICATION_DEFERRED` (`recovery_executor.py:701`).

7. **Frontend status mapping fidelity — PARTIAL GAP**
   - `TransactionDetailsPage.tsx:148-175` displays raw backend `approval_status`, `execution_status`, and `verification_status`.
   - However, `mapIncidentStatus()` (`src/api/client.ts:162-178`) and `mapRecoveryActivity()` (`src/api/client.ts:323-337`) do not map `PENDING_CONFIRMATION` or `CANCELLED`, and `RecoveryActivityStatus` (`src/types/recon.ts:134-140`) omits `rejected`, `pending_confirmation`, and `awaiting_manual_intervention`. Consequently, `PENDING_CONFIRMATION` collapses to `"approved"` in both mappers, and `FAILED` collapses to `"approved"` in `mapIncidentStatus()`.

---

## 2. Payment Contradiction Handling Assessment

Inspected `backend/app/services/auren_projector.py:147-215, 256-305`:

- **Preserves both event IDs and original evidence — PASS:** `_record_contradictory_payment_evidence()` (`auren_projector.py:147-215`) preserves the existing `payment_status`, appends both the prior `auren_envelope` (if not already recorded) and the incoming contradictory envelope with `event_id`, `payment_status`, and full `envelope` into `evidence_json["contradictory_events"]`, and sets `trusted_payment_status`.
- **Sets reconciliation flag — PASS:** Sets `ev["requires_reconciliation"] = True` (`auren_projector.py:202`) and returns `{"action": "CONTRADICTION_RECORDED", ..., "requires_reconciliation": True}`.
- **Prevents automatic financial recovery — PASS:** `project_auren_event()` returns immediately after `_record_contradictory_payment_evidence()` (`auren_projector.py:297-304`) without calling `_ensure_auren_recovery_target()` or creating any `Recovery` record.
- **Visible to incident investigation — PARTIAL GAP:**
  - `PAYMENT_STATE_CONTRADICTION` (`severity="HIGH"`) is persisted as an unresolved `Incident` with `evidence_json` readable via `GET /api/incidents/{incident_id}/evidence` (`backend/app/api/incidents.py:67-88`).
  - **Gap:** `orchestrator.investigate()` (`backend/app/agents/orchestrator.py:475-478`) has no `PAYMENT_STATE_CONTRADICTION` entry in `op_map` (it would default to `RECONCILE_RECORD`), and `IncidentService.investigate_incident()` (`backend/app/services/incident_service.py:95`) overwrites `incident.evidence_json` with `outcome.evidence`, which would drop `contradictory_events` if manual re-investigation were triggered via `IncidentService`.
- **Resolution requires authoritative evidence or manual process — PASS:** No automated recovery is created. (Note: `ReconciliationEngine` only checks `Transaction` vs `Order`, so `PAYMENT_STATE_CONTRADICTION` should only be closed manually after authoritative PSP verification.)

---

## 3. Cross-System Safety Assessment

Traced the missing-order lifecycle end-to-end:
1. **AUREN Outbox (`order_service.py`):** `order_creation_failed` / `payment.succeeded` outbox events preserve `items` (`variant_id`, `sku`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`) and `subtotal_paise`, `shipping_paise`, `tax_paise`, `amount_paise` with zero customer PII.
2. **RECON Projection (`auren_projector.py:256-351`):** Projects `Transaction` (`data_origin="AUREN"`), runs `ReconciliationEngine`, creates `MISSING_ORDER` incident with `auren_envelope` in `evidence_json`, and creates `Recovery(target="auren_commerce_api", operation_type="RECONSTRUCT_ORDER", idempotency_key=f"idem_auren_{incident.id}")`.
3. **RECON Execution (`recovery_executor.py:448-470`):** Requires backend `APPROVED` state (not expired), validates `items` and integer paise totals in `_validate_auren_reconstruction_items()` (no `var_1` fallback), and calls `auren_recovery_client.reconstruct_order()` (`backend/app/services/auren_client.py:71-77`) with `X-Service-Token` and `X-Idempotency-Key`.
4. **AUREN Authoritative Validation (`/Users/arun/Documents/Projects/AUREN - ECommerce/backend/app/commerce/routers/internal_recovery.py:103-299`):**
   - Enforces `X-Service-Token` (`401`) and `X-Idempotency-Key` (`400`).
   - Checks `InternalRecoveryRecord` idempotency (`112-118`) and existing `Order` by `merchant_reference` (`133-158`, returning `ALREADY_EXISTS`).
   - Verifies confirmed payment status (`121-125`), `INR` currency (`126-130`), active/approved `ProductVariant` & `Product` (`177-181`), authoritative `unit_price_paise` (`192-197`, `409` on mismatch), `line_total_paise` (`199-204`), `amount_paise >= subtotal_paise` (`234-239`), and atomic `stock_quantity >= quantity` decrement (`205-218`).
5. **Duplicate Order Prevention — PASS:** Enforced on RECON by PostgreSQL `FOR UPDATE` row locking + `execution_status == "COMPLETED"` guard + unique `Recovery.idempotency_key`, and on AUREN by `InternalRecoveryRecord.idempotency_key` + `Order.order_number` check.
6. **Independent Verification — PASS:** `_verify_auren_locked()` (`recovery_executor.py:681-761`) verifies via read-only `GET /api/v1/internal/recovery/verify/{merchant_reference}`.

---

## 4. Remaining Blockers (Before Production Deployment)

1. **Terminal `VERIFIED` guard in `RecoveryExecutor.verify()` (`recovery_executor.py:591-607`):** Prevent re-verification from regressing `verification_status == "VERIFIED"` to `AWAITING_EXTERNAL_CONFIRMATION` or `FAILED` on transient AUREN errors.
2. **Explicit `BLOCKED` / `AWAITING_MANUAL_INTERVENTION` state for 422 invalid context (`recovery_executor.py:168, 307-325`):** Distinguish permanent context-validation failures (`422`) from transient execution failures, and block re-calling `execute()` without a newly validated recovery plan.
3. **Frontend status mapping (`src/api/client.ts:162-178, 323-337`, `src/types/recon.ts:134-140`):** Map `PENDING_CONFIRMATION`, `FAILED`, and `REJECTED`/`CANCELLED` explicitly instead of falling back to `"approved"` or `"pending"`.
4. **Contradiction investigation wiring (`orchestrator.py:475-478`, `incident_service.py:95`):** Ensure `PAYMENT_STATE_CONTRADICTION` preserves `contradictory_events` across re-investigation and does not default to `RECONCILE_RECORD`.

---

*Note: This audit does not claim production readiness. Single-broker local Kafka, local PostgreSQL 16.15, and deterministic AI fallback remain the validated baseline.*
