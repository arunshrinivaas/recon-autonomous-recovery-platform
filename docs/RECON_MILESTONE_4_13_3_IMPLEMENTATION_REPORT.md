# RECON — Milestone 4.13.3: Diagnosis Consistency & Two-Step Human Approval Implementation Report

**Final Verdict:** **PASS** — Both defects from Milestone 4.13.2 (`DEF-413-2-01` and `DEF-413-2-02`) are fixed, covered by deterministic tests (`7 passed` in `test_diagnosis_freshness_two_step_m413_3.py`), full RECON regression (`117 passed, 9 skipped`), AUREN contract tests (`1 passed`), frontend production build (`1727` modules), and live Podman + Brave CDP UI acceptance (`AUR-2026-539000`).

---

## 1. Root Causes & Exact Source Changes

### DEF-413-2-01 (P1 — Stale diagnosis and incorrect recovery selection)
- **Root Cause**:
  1. When `order.creation_failed` arrived before `payment.succeeded`, `auren_projector.py` created a `PENDING` placeholder `Transaction` and immediately ran `orchestrator.investigate()`, whose `_ensure_recovery_plan()` fell back to `RECONCILE_RECORD` (`orders_db`) instead of `MONITOR_PENDING`.
  2. When `payment.succeeded` arrived subsequently, `auren_projector.py` updated `txn.payment_status = "SUCCEEDED"`, leaving the earlier `PENDING` diagnosis (`rca_json`) and `RECONCILE_RECORD` plan active without invalidation or re-evaluation.
- **Source Changes**:
  - `backend/app/services/evidence_freshness.py` (new): Added `compute_evidence_version()`, `is_diagnosis_stale()`, and `refresh_unresolved_incidents_on_evidence_change()`. Computes a deterministic SHA-256 fingerprint of payment status, amount, currency, incident type, matched orders, and AUREN payload `items`. When `PENDING -> SUCCEEDED` or order/payload evidence changes, preserves prior `rca_json` in `evidence_json["prior_diagnoses"]`, invalidates any prior unexecuted `APPROVED` status (recording `RECOVERY_APPROVAL_INVALIDATED_EVIDENCE_CHANGED`), upgrades `ORDER_CREATION_FAILED` → `MISSING_ORDER` and `RECONSTRUCT_ORDER` (`auren_commerce_api`), records `DIAGNOSIS_MARKED_STALE_AND_REFRESHED`, and re-investigates.
  - `backend/app/services/auren_projector.py`: Calls `refresh_unresolved_incidents_on_evidence_change()` on `PENDING -> SUCCEEDED|FAILED` transitions before early-returning for grace period; keeps `ORDER_CREATION_FAILED` with `PENDING` payment in `INVESTIGATING`.
  - `backend/app/agents/orchestrator.py`: Persists `evidence_version` and `diagnosis_stale=False` at investigation completion; maps `PENDING` payments (`ORDER_CREATION_FAILED`/`PENDING_PAYMENT`) to `MONITOR_PENDING` (`payment_gateway`, `recovery:read`) and `SUCCEEDED` + `MISSING_ORDER`/`ORDER_CREATION_FAILED` to `RECONSTRUCT_ORDER` (`auren_commerce_api` for AUREN).
  - `backend/app/services/recovery_executor.py`: Added `evidence_freshness` check to `evaluate_prechecks()`, blocked `approve()` with `409` on stale diagnosis, stored `approved_evidence_version` at approval, and revalidated both `is_diagnosis_stale()` and `approved_evidence_version == current_version` at `execute()` (`409` if evidence changed after approval).
  - `backend/app/api/incidents.py` & `backend/app/api/transactions.py`: Added audit descriptions for stale/invalidation events and exposed `diagnosis_stale` / `stale_reason`.
  - `src/types/recon.ts`, `src/api/client.ts`, `src/components/transactions/IncidentBriefing.tsx`: Added `STALE DIAGNOSIS` badge and warning banner when `diagnosis_stale` is true.

### DEF-413-2-02 (P2 — Separate approval from execution)
- **Root Cause**: `reconApi.approveRecovery()` in `src/api/client.ts` chained `POST /api/recoveries/{id}/approve` and `POST /api/recoveries/{id}/execute` back-to-back on a single modal click.
- **Source Changes**:
  - `src/api/client.ts`: Removed the chained `POST .../execute` call from `approveRecovery()`.
  - `src/components/recovery/ApprovalPanel.tsx`: Updated modal title/description to clarify that approval records operator authorization only and execution is a separate explicit step.
  - `src/components/recovery/RecoveryProgression.tsx`: Updated `isExternalAuren` check to also inspect `backendRecovery?.target === "auren_commerce_api"`.

---

## 2. Test & Regression Results

- **Milestone 4.13.3 Deterministic Suite (`backend/tests/test_diagnosis_freshness_two_step_m413_3.py`)**: **`7 passed` in `0.42s`** covering all 11 required invariants (`PENDING` never triggers reconstruction, `PENDING -> SUCCEEDED` updates diagnosis & selects `RECONSTRUCT_ORDER`, `SUCCEEDED + MISSING_ORDER` selects `RECONSTRUCT_ORDER`, stale diagnosis blocks `approve()`, post-approval evidence change blocks `execute()`, duplicate/out-of-order events produce 1 consistent plan, approval alone never executes, unapproved execution rejected `403`, execution after valid approval works, duplicate execution is idempotent, and `VERIFIED` is mandatory for `RESOLVED`).
- **Full RECON Backend Suite (`PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q`)**: **`117 passed, 9 skipped` in `82.31s`** (`0` failures).
  - *Skipped (9)*: `5` requiring `RECON_RUN_KAFKA_TESTS=1` and `4` requiring `RECON_TEST_DATABASE_URL` (live Podman PostgreSQL + Kafka verified directly in browser E2E).
- **AUREN Contract Suite (`tests/test_milestone2_internal_recovery.py`)**: **`1 passed` in `0.69s`**.
- **RECON Frontend Build (`npm run build`)**: **PASS** (`1727` modules, `3.72s`).

---

## 3. Live Browser Automation Evidence (`AUR-2026-539000` / `m413-2-482a2883`)

- **Auto-Poll Detection**: `detect_and_autopoll_ui: 9.09s` (`OverviewPage` updated without manual refresh).
- **Consistent Diagnosis & Target**:
  - `WHAT HAPPENED`: `Order-service persistence failure prevented order creation after payment succeeded.`
  - `CONFIRMED FACTS`: `Payment state: SUCCEEDED (₹4,500.00 INR)`, `Order state: MISSING`.
  - `Target`: `AUREN Internal Recovery API`, `idempotency_key`: `idem_inc_5b55bccb137a_reconstruct_order`.
  - `PRE-EXECUTION SAFETY VALIDATIONS`: 7 mandatory checks `PASS` (including `Diagnosis matches current evidence` and `AUREN order reconstruction context`), `Operator authorization valid` `NOT CHECKED`.
- **Two-Step Human Supervision**:
  - **Step 1 (`Approve recovery`, `0.71s`)**: Transitioned UI to `Approved` (`RECOVERY_APPROVED`, `NOT_STARTED`, `PENDING`) with **zero execution** (`m413_2_03_approved_ready_to_execute.png`).
  - **Step 2 (`Execute recovery`, `0.81s`)**: Executed AUREN `reconstruct-order`, ran independent verification, transitioned to `Recovered` / `RESOLVED`, and hid manual `VerificationPanel` (`m413_2_04_verified_and_audit.png`).
- **Audit Timeline & Mobile**: 6 chronological events (`3 SYSTEM`, `3 HUMAN`), `mobile_overflow: false` at `375px`, `console_errors: []`.

````carousel
![Step 1 Approved — Paused at APPROVED, Zero Execution](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/m413_2_03_approved_ready_to_execute.png)
<!-- slide -->
![Step 2 Executed & Independently Verified — RESOLVED](/Users/arun/.gemini/antigravity/brain/5d0b5d22-dc49-4de4-83d4-226be1e4b0a2/m413_2_04_verified_and_audit.png)
````
