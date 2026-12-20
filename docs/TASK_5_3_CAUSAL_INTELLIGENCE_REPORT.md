# RECON — Task 5.3: Causal RCA Accuracy & Dynamic Multi-Agent Orchestration Report

## 1. Kafka Lag Investigation — Before & After

| Aspect | Before (Task 5.2) | After (Task 5.3) |
| :--- | :--- | :--- |
| **Deployment Correlation** | `inspect_recent_deployments` matched `checkout-api v2.18.0` globally for any `AMOUNT_MISMATCH`. | Deployments are only treated as causal when `deployment.service_name` matches a service in *this transaction's* correlated `ApplicationLog` entries; unrelated deployments are placed in `correlated_unrelated_anomalies`. |
| **Kafka Event Scoping** | `inspect_kafka_events` pulled global `FAILED`/`LAGGING` events across unrelated transactions. | `inspect_kafka_events` scopes strictly to `transaction_id`, `merchant_reference`, and `correlation_id`. |
| **Causal Output for `KAFKA_CONSUMER_LAG`** | `"Deployment regression (checkout-api v2.18.0) caused order amount to diverge from settled payment."` -> `RECONCILE_RECORD` | `"Kafka consumer group lag (fulfillment-consumer on order.created, lag=250) delayed downstream event processing."` -> `RETRY_DOWNSTREAM` |

---

## 2. Dynamic Specialist Invocation Matrix & Reasoning

Specialists are selected dynamically from live evidence (never a fixed 5-agent count):

- `database_investigator`: Always invoked first for payment/order/refund parity.
- `log_investigator`: Invoked for correlated logs by `transaction_id` / `incident_id` / `correlation_id`.
- `kafka_investigator`: Invoked only when `incident_type` requires event verification (`MISSING_ORDER`, `PENDING_PAYMENT`, `UNKNOWN_STATE`) or correlated `KafkaEvent`/log references exist.
- `deployment_investigator`: Invoked only when correlated `ERROR`/`CRITICAL` logs indicate regression/saturation/persistence failures.
- `rca_recovery_planner`: Synthesizes collected evidence into `ExplainableRCASchema` (distinguishing primary cause, contributing factors, secondary symptoms, and unrelated anomalies).

| Scenario Group | Agents Invoked | Count | Status |
| :--- | :--- | :--- | :--- |
| `PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE`, `DATABASE_CONNECTION_EXHAUSTION`, `INVENTORY_RESERVATION_FAILURE`, `PARTIAL_SERVICE_OUTAGE`, `PAYMENT_GATEWAY_TIMEOUT`, `DELAYED_PAYMENT_CONFIRMATION`, `KAFKA_CONSUMER_LAG`, `EVENT_PUBLICATION_FAILURE`, `DEPLOYMENT_CHECKOUT_REGRESSION`, `NOTIFICATION_SERVICE_OUTAGE` | `database`, `log`, `kafka`, `deployment`, `rca_planner` | `5` | **PASS** |
| `DUPLICATE_PAYMENT_CALLBACK`, `DUPLICATE_ORDER_EVENT`, `RETRY_STORM`, `REFUND_PROCESSING_FAILURE`, `STUCK_ORDER_STATE` | `database`, `log`, `kafka`, `rca_planner` | `4` | **PASS** |
| `MISSING_ORDER` without correlated error logs (`test_adk_agents_registered_and_dynamically_selected`) | `database`, `log`, `kafka`, `rca_planner` | `4` | **PASS** |

---

## 3. All 15 Scenarios RCA Accuracy (Seeds `20261218` & `99102`)

| Scenario | Primary Hypothesis Produced | Proposed Operation | Accuracy vs. GT |
| :--- | :--- | :--- | :--- |
| `PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE` | Order-service persistence failure prevented order creation after payment succeeded | `RECONSTRUCT_ORDER` | **PASS** |
| `PAYMENT_GATEWAY_TIMEOUT` | Payment gateway timeout or delayed confirmation left payment in PENDING state | `MONITOR_PENDING` | **PASS** |
| `DUPLICATE_PAYMENT_CALLBACK` | Retry storm or duplicate payment/order callback created multiple order references | `RECOMMEND_REFUND` | **PASS** |
| `DUPLICATE_ORDER_EVENT` | Retry storm or duplicate payment/order callback created multiple order references | `RECOMMEND_REFUND` | **PASS** |
| `KAFKA_CONSUMER_LAG` | Kafka consumer group lag (`fulfillment-consumer` on `order.created`, `lag=250`) delayed downstream event processing | `RETRY_DOWNSTREAM` | **PASS** |
| `EVENT_PUBLICATION_FAILURE` | Event publication failure prevented outbox relay from publishing `order.created` to Kafka | `RETRY_DOWNSTREAM` | **PASS** |
| `DATABASE_CONNECTION_EXHAUSTION` | Database connection pool exhaustion prevented order persistence after payment capture | `RECONSTRUCT_ORDER` | **PASS** |
| `DEPLOYMENT_CHECKOUT_REGRESSION` | Deployment regression in `checkout-api v2.18.0` caused order calculation to diverge | `RECONCILE_RECORD` | **PASS** |
| `INVENTORY_RESERVATION_FAILURE` | Inventory reservation failure prevented order persistence after payment authorization | `RECONSTRUCT_ORDER` | **PASS** |
| `REFUND_PROCESSING_FAILURE` | Refund processing failure at payment gateway left refund in `FAILED` state | `RETRY_REFUND` | **PASS** |
| `NOTIFICATION_SERVICE_OUTAGE` | Notification service outage prevented customer confirmation after order persistence | `RETRY_DOWNSTREAM` | **PASS** |
| `RETRY_STORM` | Retry storm or duplicate payment/order callback created multiple order references | `RECOMMEND_REFUND` | **PASS** |
| `STUCK_ORDER_STATE` | Unreconciled payment state (`FAILED`) with order status `PAID` | `RETRY_DOWNSTREAM` | **PASS** |
| `PARTIAL_SERVICE_OUTAGE` | Partial order-service outage dropped order writes for captured payments | `RECONSTRUCT_ORDER` | **PASS** |
| `DELAYED_PAYMENT_CONFIRMATION` | Payment gateway timeout or delayed confirmation left payment in PENDING state | `MONITOR_PENDING` | **PASS** |

---

## 4. Benchmark Reconciliation (Task 5.1 vs. Task 5.2)

- **Task 5.1 (`100,000` txns)**: `63.510s` (`1,574.6 TPS`, `28.34 MB` peak) — measured **with Python `tracemalloc.start()` enabled**, which instruments every object allocation and adds ~7.7x runtime overhead.
- **Task 5.2 (`100,000` txns)**: `8.205s` (`12,187.9 TPS`) — measured **without `tracemalloc`**, reflecting actual SQLite `chunk_size=5000` bulk-insert + 25-incident ADK dispatch speed.

---

## 5. Recovery Safety, Regression & Remaining Limitations

- **Backend Pytest** (`backend/.venv/bin/python -m pytest backend/tests -v`): **20 passed, 0 failed** in 4.34s (**PASS**).
- **Frontend Build** (`npm run build`): `tsc -b && vite build` passed with 0 errors in 1.64s (**PASS**).
- **Live Gemini LLM**: **BLOCKED** (`GEMINI_API_KEY` / `GOOGLE_API_KEY` unset; `DETERMINISTIC_FALLBACK` verified).
- **Kafka**: **SIMULATED** via SQLite `kafka_events` table.
- **Browser Inspection**: **BLOCKED** (`DevToolsActivePort` inactive on host).
