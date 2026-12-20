# RECON Task 5.2 — Synthetic Data Intelligence Validation Report

## 1. 100,000-Transaction Demonstration Dataset Counts

Generated using `SyntheticDataEngine(seed=20261218, chunk_size=5000).generate(profile="DEMONSTRATION")`:

- **Elapsed Time**: `8.205s`
- **Throughput**: `12,187.9 TPS`
- **Orphan Check**: `order_items = 0`, `shipment_records = 0` (**PASS**)

| Entity Table | Exact Record Count |
| :--- | :--- |
| `synthetic_customers` | `1,000` |
| `synthetic_merchants` | `5` |
| `transactions` | `100,000` |
| `orders` | `99,995` |
| `order_items` | `99,990` |
| `inventory_items` | `5` |
| `inventory_reservations` | `2` |
| `refund_records` | `2` |
| `shipment_records` | `99,990` |
| `kafka_events` | `25` |
| `outbox_events` | `100,000` |
| `application_logs` | `25` |
| `deployment_history` | `2` |
| `incidents` | `25` |
| `recoveries` | `25` |
| `synthetic_scenario_ground_truth` | `25` |

---

## 2. Three Scenario End-to-End Investigation Results

All investigations ran in `DETERMINISTIC_FALLBACK` mode (`GEMINI_API_KEY` / `GOOGLE_API_KEY` unset -> Live Gemini **BLOCKED**). Ground truth was never exposed to the agents.

| Scenario | Txn & Incident | Agents Invoked | RCA Hypothesis vs. Ground Truth | Proposed Recovery | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A. `PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE`** | `txn_ind_0099976` / `inc_2e5695093959` (`MISSING_ORDER`) | `database`, `log`, `kafka`, `deployment`, `rca_recovery_planner` | **RCA**: Order-service persistence failure prevented order creation after payment succeeded. **GT**: Orders service transaction rolled back due to lock timeout. | `RECONSTRUCT_ORDER` | **PASS (Correct)** |
| **B. `KAFKA_CONSUMER_LAG`** | `txn_ind_0099980` / `inc_e69809baf78c` (`AMOUNT_MISMATCH`) | `database`, `log`, `kafka`, `deployment`, `rca_recovery_planner` | **RCA**: Identified `checkout-api v2.18.0` deployment regression. **GT**: Consumer group lag spiked to 250+ messages. | `RECONCILE_RECORD` | **PARTIALLY CORRECT** |
| **C. `DEPLOYMENT_CHECKOUT_REGRESSION`** | `txn_ind_0099983` / `inc_b510cd6b0349` (`AMOUNT_MISMATCH`) | `database`, `log`, `kafka`, `deployment`, `rca_recovery_planner` | **RCA**: Deployment regression (`checkout-api v2.18.0`) caused order amount to diverge. **GT**: Release `v2.18.0` introduced GST rounding mismatch. | `RECONCILE_RECORD` | **PASS (Correct)** |

---

## 3. Recovery Workflow & Idempotency Validation (Scenario A)

Executed on `txn_ind_0099976` (`PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE`):

- `approval_status`: `APPROVED` (operator `qa-lead@recon.local`)
- `execution_status` (1st call): `COMPLETED`
- `verification_status`: `VERIFIED`
- `execution_status` (2nd idempotent call): `COMPLETED`
- `orders_count_after_idempotent_exec`: `1` (no duplicate order created)
- **Status**: **PASS**

---

## 4. Browser Interface Validation

- **Status**: **BLOCKED** — Chrome remote debugging (`DevToolsActivePort`) is not active on this host, so live browser UI inspection was not performed.

---

## 5. Remaining Limitations

1. **Live LLM**: `GEMINI_API_KEY` / `GOOGLE_API_KEY` unset; `DETERMINISTIC_FALLBACK` is active.
2. **Kafka**: Simulated in SQLite `kafka_events` (`SIMULATED_SQLITE`), not a live Kafka broker.
3. **Browser UI**: Live Chrome inspection remains unverified on this host.
