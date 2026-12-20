# RECON Milestone 4.8.4 — Autonomous Operations Reliability & Failure Recovery

**Decision:** **CONDITIONAL PASS**  
*(All reliability, concurrency, durable correlation-deadline, worker-restart, Kafka-outage recovery, and latency checks **PASSED** in the local Podman deployment and automated suites. Marked **CONDITIONAL PASS** because local Podman single-host testing does not substitute for multi-node production chaos testing, and `postgres` / `auren-backend` hard-kill failover was validated via automated unit/fault tests + `podman` Kafka/worker restarts rather than multi-node HA failover.)*

---

## 1. Test Topology

- **AUREN**: `auren-backend` (`127.0.0.1:18000->8000`), `auren-ecommerce_postgres_1`, `auren-ecommerce_redis_1` (`auren-ecommerce_auren-internal`).
- **RECON**: `e-commercerecoveryagent_recon-api_1` (`RECON_RUNTIME_ROLE=api`), `e-commercerecoveryagent_recon-worker_1` (`RECON_RUNTIME_ROLE=worker`), `e-commercerecoveryagent_recon-frontend_1` (`8080`), `e-commercerecoveryagent_postgres_1`, `e-commercerecoveryagent_kafka_1` (`9092`).
- **Shared Network**: `recon-auren-shared` (external Podman bridge).
- **LLM Mode**: `RECON_LLM_ROUTING_ENABLED=false` (deterministic fallback; **0** external LLM requests).

---

## 2. Phase 1 — Correlation & Missing-Order Detection Audit + Fix

### Audit Findings
1. Before Milestone 4.8.4, `auren_projector.py` returned `AWAITING_ORDER_GRACE` without persisting a per-correlation deadline, and `OutboxService.recover_missed_transactions()` did not track AUREN grace windows.
2. **Critical bug found during live testing**: `BackgroundServiceManager.start()` (`backend/app/services/worker_lifecycle.py`) did **not** start `monitor_worker` when `RECON_EVENT_BUS_MODE=kafka`, so expired grace deadlines were never evaluated in Kafka mode.

### Fixes Implemented
- **Durable PostgreSQL Correlation Tracker**: Added `AurenCorrelationState` (`auren_correlation_states` table via Alembic migration `c5d2e8f9a102`) storing `merchant_reference`, `correlation_id`, `transaction_id`, `payment_state`, `order_state`, `first_seen_at`, `deadline_at`, `last_evaluated_at`, and `resolution_state`.
- **Projector Integration**: Updated `backend/app/services/auren_projector.py` (`_upsert_correlation_state`, `evaluate_expired_auren_correlations`) to persist deadlines on `AWAITING_ORDER`, reconcile delayed `order.created` before raising incidents, protect against monotonic regression, and never treat `PENDING` as `FAILED`.
- **Kafka-Mode Monitor Activation**: Updated `backend/app/services/worker_lifecycle.py` and `backend/app/services/monitoring_worker.py` so `monitor_worker` runs `evaluate_expired_auren_correlations()` in Kafka mode (without running simulated outbox polling), and updated `OutboxService.recover_missed_transactions()` to skip `data_origin == "AUREN"` rows managed by `auren_correlation_states`.

---

## 3. Phase 2 & 3 — Concurrency, Failure Injection & Recovery Evidence

| Scenario / Failure Mode | Procedure | Observed Behaviour & Evidence |
| :--- | :--- | :--- |
| **4 Concurrent Checkouts** (`run_id=5da6b3f5`) | 4 parallel `POST /api/v1/checkout` calls (`ThreadPoolExecutor`) | All **4** projected & reconciled (`auren_correlation_states.resolution_state='RECONCILED'`), **0** false incidents |
| **Silently Dropped `order.created` + Worker Restart During Grace Window** | Published `payment.succeeded` (`AUR-DROP-5DA6B3F5`) with no `order.created`; confirmed `AWAITING_ORDER` (`deadline_at = 09:37:53.550375+00`); executed `podman restart e-commercerecoveryagent_recon-worker_1` during 5s grace window | Restarted worker evaluated persisted deadline and transitioned to `INCIDENT_RAISED | MISSING_ORDER | AWAITING_APPROVAL` |
| **Kafka Broker Interruption** (Milestone 4.8.2/4.8.4) | Stopped `e-commercerecoveryagent_kafka_1`, executed AUREN checkout `AUR-2026-74729A`, restarted Kafka | Checkout returned HTTP 201; outbox rows preserved in AUREN PostgreSQL, published on broker recovery, and projected `SUCCEEDED | CONFIRMED` in RECON |
| **Duplicate & Out-of-Order Events** (`test_milestone_4_8_1` & `4_8_3`) | Same `event_id`, duplicate `payment.succeeded`/`order.created`, `order.created` before `payment.succeeded`, `payment.initiated` after `payment.succeeded` | Deduplicated (`DUPLICATE_EVENT_IGNORED` / `IDEMPOTENT_PAYMENT_STATE`); zero state regression |
| **AUREN Failure / Timeout / Invalid Token** (`test_milestone_4_8_3`) | Simulated 504 timeout, 503 unavailable, 401 token, 422 mismatch | 504 → `PENDING_CONFIRMATION`; 503/401 → `FAILED` (retryable); 422 → `AWAITING_MANUAL_INTERVENTION` (`BLOCKED`) |

---

## 4. Phase 5 — Actual Operational Measurements (Live Podman)

| Metric | Measured Value |
| :--- | :--- |
| **4 Concurrent Checkouts E2E Projection Latency** | **2574.50 ms** total (~643.6 ms/checkout amortized) |
| **Worker Restart Time** (`podman restart e-commercerecoveryagent_recon-worker_1`) | **2619.89 ms** |
| **Silent-Drop Incident Detection Latency** (5s grace + 2.62s restart + ~14s Kafka group rejoin) | **23788.51 ms** |
| **Recovery Execution + Independent Verification Latency** (`rec_c790cf92f21d`) | **261.48 ms** (`VERIFIED`) |
| **Kafka Consumer Lag** (`recon-incident-investigation`, partitions 0–2 on `recon.orders.events` & `recon.transactions.events`) | **0** across all 6 partitions |
| **DLQ Volume** (`kafka_dlq_events`) | **0** |

---

## 5. Remaining Limitations & Test Results

- **Limitations**: Local single-host Podman deployment is not a substitute for multi-node production chaos/failover testing; `monitor_worker` starts after `kafka_consumer_manager.start_all()` (~14s Kafka group-rejoin on restart), which adds to post-restart deadline evaluation latency.
- **RECON Full SQLite Suite** (`PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q`): **102 passed, 9 skipped in 51.32s** (live Kafka/PostgreSQL/LLM tests skipped in default SQLite mode).
