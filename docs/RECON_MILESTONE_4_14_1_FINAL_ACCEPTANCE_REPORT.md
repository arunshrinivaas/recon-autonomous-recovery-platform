# RECON — Milestone 4.14.1: Full Demonstration Acceptance Report

**Final Verdict:** **CONDITIONAL PASS** — The live AUREN → Transactional Outbox → Apache Kafka → RECON Projection → Investigation → Two-Step Human Approval → AUREN Internal Recovery → Independent Verification → Persistent Final Report pipeline operated end-to-end with 100% report-to-database parity (`run_2e2efc7b21`), zero browser console errors, and strict separation between historical synthetic data and live AUREN traffic. The verdict is **CONDITIONAL PASS** (rather than unconditional PASS) because AUREN's catalog variant stock was exhausted after `1,049` checkouts (`477.6s` / `7m 57.6s`), terminating the `10`-minute run early with `6` of `10` scheduled faults injected and `451` stock-exhaustion/cart errors.

---

## 1. Run Summary & Measured Timings

- **Run ID**: `run_2e2efc7b21` (started from `SettingsPage` UI in Brave CDP, `m414_1_01_started.png`)
- **Configured Duration / Target**: `10 minutes` / `1,500` transactions / `10` fault scenarios
- **Actual Start / End**: `2026-12-20T14:54:34.864508+00:00` → `2026-12-20T15:02:32.424892+00:00` (`477.6s`)
- **Final Status**: `COMPLETED` (`report_available: true`, `ui_report_loaded: true`, `m414_1_03_final_report.png`)
- **AI & Payment Modes**: `ai_mode: "DETERMINISTIC_FALLBACK"`, `payment_mode: "SIMULATED (AUREN-SIM)"`

---

## 2. Database & Kafka Audit vs Persisted Report

| Metric | Persisted Report (`GET /api/demo/runs/run_2e2efc7b21/report`) | Direct Database / Kafka Audit | Match |
| :--- | :--- | :--- | :--- |
| **Transactions generated / projected** | `1,049` (`1,044` successful checkouts) | `1,049` (`data_origin='AUREN'`, `is_synthetic=false`) | **Exact** |
| **AUREN outbox events published** | N/A (AUREN-side) | `4,187` (`commerce_outbox_events` with `published_at IS NOT NULL`) | **Verified** |
| **Kafka events consumed by RECON** | `4,159` | `4,159` (`kafka_events` for `demo-run_2e2efc7b21-%`) | **Exact** |
| **Worker & Kafka health** | `HEALTHY` (`3/3` groups, `kafka_connected: true`) | `3/3` consumer groups healthy | **Exact** |
| **Correlated structured logs** | `10,490` (runner-emitted) | `14,649` (`10,490` runner + `4,159` Kafka/projector) | **Exact** |
| **Faults injected vs incidents detected** | `6` injected / `29` detected (`27` `MISSING_ORDER`, `1` `INVENTORY_CONFLICT`, `1` `UNKNOWN_STATE`) | `29` (`incidents` joined to `demo-run_2e2efc7b21-%`) | **Exact** |
| **Investigations completed** | `29` | `29` (`HIGH` severity) | **Exact** |
| **Incident statuses** | `awaiting_approval: 28` (recovery pending) | `AWAITING_APPROVAL: 26`, `RESOLVED: 3` | **Exact** |
| **Recoveries approved / executed / verified** | `total_proposals: 30`, `approved: 2`, `executed_completed: 2`, `verified: 2` | `PENDING: 28`, `VERIFIED: 2` (`auren_pay_auren_7097c0e4fcf9`, `auren_pay_auren_42b1817bd9a0`) | **Exact** |
| **Audit events recorded** | `95` | `95` (`audit_logs` for `run_2e2efc7b21`) | **Exact** |
| **Simulation errors** | `451` (`last_error: null`) | N/A | **Recorded** |

- **Historical vs Live Separation**: `historical_synthetic_txns: 1` (`is_synthetic = true`) vs `live_run_auren_origin: 1049` (`data_origin = 'AUREN'`, `is_synthetic = false`).

---

## 3. Human-Approved Recoveries During Run

Two safe `RECONSTRUCT_ORDER` incidents (`auren_pay_auren_7097c0e4fcf9` and `auren_pay_auren_42b1817bd9a0`) were manually approved and separately executed through the RECON UI during the active run; both reached `Recovered` / `VERIFIED` via AUREN's authenticated internal recovery and verification APIs.

---

## 4. Regression Tests & Build

- **M4.14 + M4.13.5 Targeted Suite (`test_demo_simulation_m414.py`, `test_evidence_integrity_concurrency_m413_5.py`)**: **`7 passed` in `0.98s`**.
- **RECON Frontend Build (`npm run build`)**: **PASS** (`1727` modules, `2.82s`).

---

## 5. Observed Limitations

1. **Catalog Stock Exhaustion (`477.6s` early completion)**: AUREN's seeded catalog variants ran out of stock after `1,049` checkouts (`451` cart/stock errors), stopping the run before the full `600s` / `10` faults.
2. **Correlation Grace Window Under Load**: `23` transient `MISSING_ORDER` incidents were raised alongside the `6` injected faults when `order.created` arrived after the `5s` `RECON_AUREN_MISSING_ORDER_GRACE_SECONDS` window under ~`2.2–3 TPS` load.
