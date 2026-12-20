# RECON — Demo Showcase Scenario Pack & Operator Decision Experience Acceptance Report

**Date:** 2026-12-20  
**Verdict:** **PASS**

---

## 1. Phase 1 — Architecture & Root-Cause Audit (496-Transaction Run `run_c3c05f1b70`)

### 1.1 Lifecycle Trace
1. `SettingsPage` -> `POST /api/demo/runs/start` -> `DemoSimulationManager.start_run()` (`backend/app/services/demo_runner.py`).
2. `_execute_run()` provisions AUREN demo inventory (`DEMO-SIM-01`..`DEMO-SIM-05`), creates carts via `POST /api/v1/cart/items`, and submits checkouts via `POST /api/v1/checkout` with time-paced `demo_fault` injections.
3. AUREN persists orders/payments/outbox events in `auren_commerce` and publishes to Kafka (`recon.transactions.events`, `recon.orders.events`).
4. `recon-worker` (`recon-incident-investigation`) projects events via `auren_projector.py`, detects anomalies, investigates via `orchestrator.py`, and creates `Recovery` proposals (`AWAITING_APPROVAL`).
5. Operators review `IncidentBriefing`, approve/reject, execute via AUREN internal APIs, and independently verify outcomes.

### 1.2 Why `run_c3c05f1b70` Generated 496 Transactions & 3 Incidents (Target: 1,500)
- **Evidence from `GET /api/demo/runs/current` and PostgreSQL:**
  - `run_id`: `run_c3c05f1b70`, `status`: `COMPLETED`, `elapsed_seconds`: `227.3s` (of `600s`).
  - `transactions_generated`: `496`, `stock_cart_errors`: `1,004` (`496 + 1,004 = 1,500`).
- **Root cause:** In `demo_runner.py` (`_execute_run()`), when `POST /api/v1/cart/items` fails without `409`/`422` (missing `X-Cart-Session` header), `stock_cart_errors` increments **and `seq += 1` still advances** toward `target_transactions=1500`. Thus `seq` reached `1,500` at `227.3s`, terminating the loop early.
- **Why only 3 incidents awaited approval:** Faults are scheduled in `fault_queue` by elapsed time across `600s`. By `227.3s`, only `4` of `10` faults had fired (`order_creation_failed` -> `MISSING_ORDER`, `payment_pending` -> non-anomalous `0` incidents, `payment_failed` -> `UNKNOWN_STATE`, `inventory_reservation_failed` -> `INVENTORY_CONFLICT`), yielding `3` incidents awaiting action.

---

## 2. Implementation Summary

- **Backend Showcase Service (`backend/app/services/demo_showcase.py`):**
  - Implemented `seed_showcase_pack()`, `reset_showcase_pack()`, `get_showcase_status()`, and `derive_decision_recommendation()`.
  - All showcase records use `data_origin="DEMO_SHOWCASE"`, `is_synthetic=True`, and `showcase-*` correlation IDs; `reset_showcase_pack()` deletes only `DEMO_SHOWCASE` / `showcase-%` records, leaving `AUREN` and historical `SYNTHETIC` data untouched.
- **Backend APIs (`backend/app/api/demo.py`, `transactions.py`, `dashboard.py`, `schemas/transaction.py`):**
  - Added `GET /api/demo/showcase/status`, `POST /api/demo/showcase/seed`, and `POST /api/demo/showcase/reset` (protected by `synthetic:manage` / `system:read` and blocked in `PRODUCTION`).
  - Exposed `data_origin` in `TransactionOut` and ensured `decision_recommendation` is populated on `rca` for both showcase and live incidents.
- **Frontend (`src/types/recon.ts`, `src/api/client.ts`, `TransactionRow.tsx`, `IncidentBriefing.tsx`, `SettingsPage.tsx`):**
  - Added `DEMO SHOWCASE` badges on `TransactionRow` and `IncidentBriefing`.
  - Added the **Operator decision recommendation** panel (`RECOMMENDED: APPROVE | REJECT | WAIT | ESCALATE`, explanation, preconditions, risks of proceeding) in `IncidentBriefing`.
  - Added the **Demo showcase scenario pack (8 curated cases)** card in `SettingsPage.tsx` with seed/reset controls and visible mutation error banners.

---

## 3. Eight-Scenario Catalogue & Expected Outcomes

| Key | Ref | Amount | Incident Type | Recommended Operation | Recommended Decision | Expected Outcome |
|---|---|---|---|---|---|---|
| `sc_01` | `AUR-SC-01` | ₹4,500.00 | `MISSING_ORDER` | `RECONSTRUCT_ORDER` | **APPROVE** | Reconstructs missing order safely with preserved item context |
| `sc_02` | `AUR-SC-02` | ₹7,250.00 | `INVENTORY_CONFLICT` | `RELEASE_INVENTORY` | **APPROVE** | Releases orphaned reservation hold cleanly |
| `sc_03` | `AUR-SC-03` | ₹3,199.00 | `SHIPMENT_CREATION_FAILED` | `RETRY_SHIPMENT_DISPATCH` | **ESCALATE** | Escalates to fulfilment ops to verify carrier manifest before retry |
| `sc_04` | `AUR-SC-04` | ₹2,499.00 | `PENDING_PAYMENT_UNCERTAIN` | `MONITOR_PENDING` | **WAIT** | Waits for final PSP settlement; blocks premature reconstruction/refund |
| `sc_05` | `AUR-SC-05` | ₹5,400.00 | `DUPLICATE_PAYMENT` | `VOID_OR_REFUND` | **ESCALATE** | Escalates to PSP settlement check before authorizing refund |
| `sc_06` | `AUR-SC-06` | ₹1,850.00 | `FAILED_PAYMENT` | `NOTIFY_OR_CLOSE` | **APPROVE** | Closes incident cleanly with zero financial mutation |
| `sc_07` | `AUR-SC-07` | ₹6,800.00 | `AMOUNT_MISMATCH` | `RECONCILE_RECORD` | **REJECT** | Rejects/blocks automated recovery due to INR vs USD mismatch |
| `sc_08` | `AUR-SC-08` | ₹4,950.00 | `STALE_EVIDENCE_PRECONDITION` | `RECONSTRUCT_ORDER` | **REJECT** | Flags `STALE DIAGNOSIS` (`409` on approve); requires fresh investigation |

---

## 4. Automated Test & Build Results

| Check | Command | Result |
|---|---|---|
| **Demo Showcase & Safety Tests** | `PYTHONPATH=. backend/.venv/bin/pytest backend/tests/test_demo_showcase.py -q` | **2 passed** (0 failed) |
| **Full RECON Backend Suite** | `PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q` | **131 passed, 9 skipped** (0 failed) |
| **RECON Frontend Build** | `npm run build` | **Succeeded** (`vite build` exit 0) |

---

## 5. Live Podman Browser Validation & Screenshots

- **Environment:** `http://127.0.0.1:8080` (`Environment: DEMO · Database: POSTGRESQL · Event bus: Apache Kafka`), authenticated as `admin@recon.local`, `console_errors: []`.
- **Verified in Browser (`walkthrough_showcase.py`):**
  - `Settings`: Reset & seeded 8 showcase scenarios -> `8 active` (`showcase_01_settings.png`).
  - `Transactions` (`Awaiting approval` filter): All showcase rows rendered with `DEMO SHOWCASE` badges alongside live `AUREN` transactions without badges (`showcase_02_transactions.png`).
  - `AUR-SC-01`: `RECOMMENDED: APPROVE` (`showcase_03_sc01_approve.png`).
  - `AUR-SC-04`: `RECOMMENDED: WAIT`.
  - `AUR-SC-05`: `RECOMMENDED: ESCALATE`.
  - `AUR-SC-07`: `RECOMMENDED: REJECT`.
  - `AUR-SC-08`: `STALE DIAGNOSIS` badge + `RECOMMENDED: REJECT` (`showcase_04_sc08_stale.png`).

---

## 6. Limitations

- Showcase scenarios are seeded in RECON PostgreSQL (`data_origin="DEMO_SHOWCASE"`) and do not create corresponding order/cart rows in AUREN's `auren_commerce` database; therefore, executing `rec_sc_01_missing_order` against live AUREN APIs is intended for UI/approval/safety demonstration rather than live AUREN order mutation (use the live `AUREN` simulation run for end-to-end AUREN API execution).
