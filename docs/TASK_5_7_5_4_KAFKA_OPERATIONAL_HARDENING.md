# RECON — Task 5.7.5.4: Kafka Consumer Operational Hardening & Failure-Recovery Audit

## 1. Phase 1 Architecture Audit Findings

A read-only audit of `backend/app/services/kafka_consumer.py`, `backend/app/api/system.py`, `backend/app/main.py`, `backend/app/models/consumer_idempotency.py`, and `backend/app/api/auth.py` identified seven operational reliability and observability gaps:

1. **Abrupt shutdown (`stop()`)**: `stop()` immediately cancelled `_task` without draining in-flight `process_message()` DB transactions or offset commits, and `start()` could leak `_dlq_producer` if `_consumer.start()` failed.
2. **Unowned offset commit race on rebalance**: `_RebalanceTracker.on_partitions_revoked()` cleared `assigned_partitions` without tracking `TopicPartition` ownership or waiting for in-flight work, and `process_message()` did not verify partition ownership before calling `commit()`.
3. **Unbounded/sequential batch handling**: `_consume_loop()` processed partitions sequentially without a bounded concurrency semaphore or per-partition task isolation.
4. **No stale `PROCESSING` lease recovery**: `_execute_db_tx()` only inserted `COMPLETED` at the end of a transaction and did not claim an explicit `PROCESSING` lease or recover stale `PROCESSING` rows left by crashed workers.
5. **Broker outage `connected` flag & DLQ durability**: After a broker outage in `_consume_loop()`, `self.connected` was never restored to `True` upon recovery, and DLQ events were only published to `recon.dlq.events` without a durable DB table (`kafka_dlq_events`) for operator inspection/replay.
6. **Incomplete `/api/system/health` observability**: `health_snapshot()` lacked `healthy`, real Kafka `lag` (`None` when unavailable), `last_failure_at`, `last_failure_error`, `retry_count`, `throughput_eps`, `avg_latency_ms`, `last_latency_ms`, `rebalance_count`, `skipped_unowned_commits`, and `stale_processing_count`.
7. **Missing authorized DLQ inspection & replay endpoints**: No authenticated API existed to inspect DLQ records or trigger idempotent operator replay.

---

## 2. Changes Made

- **[consumer_idempotency.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/models/consumer_idempotency.py)** & **[models/__init__.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/models/__init__.py)**: Added `KafkaDlqEvent` (`kafka_dlq_events` table) tracking `event_id`, `consumer_group`, `original_topic`, `original_partition`, `original_offset`, `failure_reason`, `retry_count`, `raw_payload`, `status`, `failed_at`, `replay_count`, `last_replayed_at`, `last_replayed_by`, and `last_replay_result`.
- **[87fb9fa17633_add_kafka_dlq_events_table.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/alembic/versions/87fb9fa17633_add_kafka_dlq_events_table.py)**: Alembic migration applied to `recon_baseline_db` (`87fb9fa17633 (head)`), preserving `ix_incidents_unresolved_unique`.
- **[kafka_consumer.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/services/kafka_consumer.py)**:
  - Graceful shutdown drain window (`stop(drain_timeout=5.0)`) awaiting `_task` and `_in_flight_tasks`, plus cleanup on `start()` failure.
  - Partition ownership tracking (`owned_partitions`, `is_partition_owned`, `_commit_offset_if_owned`, `skipped_unowned_commits`, `rebalance_count`) so revoked partitions never commit offsets.
  - Bounded concurrency across partitions (`max_concurrency=4`, `asyncio.Semaphore`) while preserving strict offset ordering within each partition.
  - Explicit `PROCESSING` -> `COMPLETED` lifecycle with atomic stale-lease reclamation and `recover_stale_processing_records()` / `count_stale_processing_records()`.
  - Automatic `connected` recovery and bounded exponential backoff on broker errors.
  - Live `compute_lag()` (returning `None` when disconnected/unavailable, never faking `0`), `throughput_eps`, `avg_latency_ms`, `last_latency_ms`, `last_failure_at`, `last_failure_error`, `retry_count`, and `healthy`.
- **[system.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/api/system.py)**:
  - Made `GET /api/system/health` async using `await kafka_consumer_manager.get_health_async()`.
  - Added `GET /api/system/dlq` and `POST /api/system/dlq/{dlq_id}/replay` gated by `Depends(require_operator)`.
- **[test_database_foundation.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/tests/test_database_foundation.py)**: Updated expected model count from `21` to `22`.
- **[test_kafka_consumer_hardening.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/tests/test_kafka_consumer_hardening.py)**: Added 6 test functions covering all 12 failure-injection scenarios.

---

## 3. Failure-Injection Scenarios & Outcomes

All 12 required scenarios were validated in `backend/tests/test_kafka_consumer_hardening.py` against PostgreSQL 16.15 and the local KRaft Kafka broker (`6 passed in 16.63s`):

| # | Scenario | Outcome | Verified Invariant |
|---|---|---|---|
| 1 | Consumer shutdown during active processing | **PASS** | `stop(drain_timeout=3.0)` waited for in-flight handler + DB commit + offset commit before closing. |
| 2 | Broker unavailable during consumption | **PASS** | `connected=False`, `healthy=False`, `status="DEGRADED"`, `lag=None`, error captured in `last_failure_error`. |
| 3 | PostgreSQL unavailable during processing | **PASS** | Bounded retries (`retry_count=1`), routed to `recon.dlq.events` (`dlq_count=1`), offset committed only after DLQ publish. |
| 4 | Restart after DB commit before offset commit | **PASS** | Redelivery detected `COMPLETED` in `consumer_processed_events`, returned `DUPLICATE`, and committed offset `{tp: 501}`. |
| 5 | Partition rebalance during active processing | **PASS** | Revoked `tp0` skipped offset commit (`skipped_unowned_commits=1`, `commit` not awaited) while DB tx committed safely. |
| 6 | Stale `PROCESSING` record recovery | **PASS** | `count_stale_processing_records()==1`, reclaimed via `_execute_db_tx`, and explicit `recover_stale_processing_records()` transitioned stale row to `FAILED_STALE`. |
| 7 | Retry exhaustion & DLQ routing | **PASS** | Exhausted retries persisted `KafkaDlqEvent(status="PENDING")` and published to `recon.dlq.events`. |
| 8 | Repeated DLQ replay & authorization | **PASS** | Unauthenticated calls returned `401`; 1st replay returned `REPLAYED`, 2nd returned `SKIPPED_DUPLICATE`; 1 notification created; 0 auto-executed recoveries. |
| 9 | Duplicate event delivery (10x) | **PASS** | All 10 duplicate deliveries returned `DUPLICATE` with zero extra business mutations. |
| 10 | Multiple consumers in the same group | **PASS** | `c_ana_1` and `c_ana_2` in the same `recon-ana-multi-*` group split partitions and processed without overlap (`ana_total == ana_db_count`). |
| 11 | High-volume processing & bounded concurrency | **PASS** | 15 outbox events published & processed concurrently (`max_concurrency=3`) with `throughput_eps > 0`, `avg_latency_ms >= 0`, `lag >= 0`. |
| 12 | Independent incident, analytics & notification groups | **PASS** | All 3 groups processed independently; 15 incidents created (1 `MISSING_ORDER`, 14 `PENDING_PAYMENT`), 0 auto-executed recoveries. |

---

## 4. Regression & Acceptance Test Results

| Check | Command | Result |
|---|---|---|
| Failure-injection suite (PG + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests/test_kafka_consumer_hardening.py -v` | **PASS** (`6 passed in 16.63s`) |
| Full backend suite (PostgreSQL 16.15 + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`48 passed in 54.33s`, 0 failed, 0 skipped) |
| SQLite regression suite | `backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`41 passed, 7 skipped in 33.19s`) |
| Frontend production build | `npm run build` (`tsc -b && vite build`) | **PASS** (`built in 5.12s`) |
| Alembic baseline revision | `RECON_DATABASE_MODE=postgresql RECON_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_baseline_db" backend/.venv/bin/alembic current` | **PASS** (`87fb9fa17633 (head)`) |
| `backend/recon.db` preservation | `SELECT COUNT(*) FROM transactions` | **PASS** (`5` transactions preserved) |

---

## 5. Known Limitations & Remaining Production-Readiness Gaps

1. **Single-broker local Kafka**: Validated on a single-node local KRaft broker (`127.0.0.1:9092`, `replication_factor=1`). Multi-broker replication (`min.insync.replicas`), TLS/SASL authentication, and Kafka ACLs are not yet provisioned.
2. **In-memory operator sessions**: `ACTIVE_SESSIONS` in `backend/app/api/auth.py` is process-local; production deployments should back operator tokens with durable/JWT/SSO validation.
3. **At-least-once delivery semantics**: RECON guarantees at-least-once Kafka delivery with transactional PostgreSQL idempotency (`(consumer_group, event_id)`), not end-to-end exactly-once delivery.
4. **LLM availability**: `orchestrator.investigate` uses `DETERMINISTIC_FALLBACK` when no Gemini API key is configured.
