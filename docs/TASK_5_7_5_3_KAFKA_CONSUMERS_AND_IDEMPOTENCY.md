# RECON — Task 5.7.5.3: Kafka Consumers, Idempotency & Event-Driven Processing

## 1. Overview

Task 5.7.5.3 implements real `aiokafka` consumers for RECON when `RECON_EVENT_BUS_MODE=kafka`, paired with PostgreSQL transactional idempotency, manual offset commits (`enable_auto_commit=False`), dead-letter queue (`recon.dlq.events`) routing, rebalance tracking, and `/api/system/health` consumer reporting.

**Delivery semantics**: At-least-once Kafka delivery with transactional, idempotent consumer processing in PostgreSQL. RECON does **not** claim end-to-end exactly-once delivery; instead, duplicate deliveries, consumer crashes before/after offset commit, and DLQ replays are handled safely via `(consumer_group, event_id)` uniqueness inside the same database transaction as business state updates.

Simulated mode (`RECON_EVENT_BUS_MODE=simulated`) and SQLite default mode (`RECON_DATABASE_MODE=sqlite`) remain unchanged and operational.

---

## 2. Consumer Groups & Topic Subscriptions

Managed by `ReconKafkaConsumerManager` (`kafka_consumer_manager` in `backend/app/services/kafka_consumer.py`):

| Consumer Group | Subscribed Topics | Handler | Responsibility |
|---|---|---|---|
| `recon-incident-investigation` | `recon.transactions.events`, `recon.orders.events` | `_handle_incident_investigation` | Runs deterministic `ReconciliationEngine`, creates/correlates unresolved incidents via `IncidentService.create_or_get_unresolved`, and dispatches dynamic specialist investigation (`orchestrator.investigate`) for new/uninvestigated incidents. Never auto-executes financial recovery. |
| `recon-analytics` | `recon.transactions.events`, `recon.orders.events`, `recon.recoveries.events` | `_handle_analytics` | Updates durable `operational_analytics` aggregate counters (`events_processed_total`, `transactions_events_total`, `orders_events_total`, `recoveries_events_total`) without modifying financial source-of-truth tables. |
| `recon-notifications` | `recon.transactions.events`, `recon.orders.events`, `recon.recoveries.events` | `_handle_notifications` | Persists durable `notification_records` (unique on `(event_id, notification_type)`) for incident/recovery status tracking without executing recovery actions. |

---

## 3. Durable Idempotency & Analytics/Notification Schema

Added in `backend/app/models/consumer_idempotency.py` and applied via Alembic migration `backend/alembic/versions/56d5b07e696d_add_kafka_consumer_idempotency_tables.py`:

1. **`consumer_processed_events`** (`ConsumerProcessedEvent`):
   - Columns: `id`, `consumer_group`, `event_id`, `topic`, `partition`, `offset`, `processing_status`, `error_detail`, `processed_at`.
   - Constraint: `UniqueConstraint("consumer_group", "event_id", name="uq_consumer_group_event_id")`.
2. **`operational_analytics`** (`OperationalAnalytic`):
   - Columns: `id`, `metric_key` (unique), `metric_value`, `updated_at`.
3. **`notification_records`** (`NotificationRecord`):
   - Columns: `id`, `event_id`, `notification_type`, `target_entity_id`, `message`, `status`, `created_at`.
   - Constraint: `UniqueConstraint("event_id", "notification_type", name="uq_notification_event_type")`.

---

## 4. Transactional Processing & Offset Commit Sequence

Each `ReconKafkaConsumer` configures `AIOKafkaConsumer` with `enable_auto_commit=False` and runs synchronous SQLAlchemy work inside `asyncio.to_thread(...)` so the asyncio event loop is never blocked:

1. Receive Kafka record `(topic, partition, offset, value)`.
2. Validate JSON envelope (`event_id`, `event_type`, `schema_version`, `aggregate_id`) and `schema_version == "1.0"` via `validate_event_envelope`. Invalid/unsupported payloads route immediately to `recon.dlq.events` and advance the offset so poison messages do not stall the partition.
3. Open a PostgreSQL transaction (`database.SessionLocal()`).
4. Query `consumer_processed_events` for `(consumer_group, event_id)`.
   - If already present (`COMPLETED`), skip business processing, increment `duplicate_count`, roll back/close cleanly, and commit the Kafka offset `{TopicPartition(topic, partition): offset + 1}`.
5. Execute the consumer handler (`_handle_incident_investigation`, `_handle_analytics`, or `_handle_notifications`) within the same transaction.
6. Insert `ConsumerProcessedEvent(consumer_group=..., event_id=..., topic=..., partition=..., offset=..., processing_status="COMPLETED")` in the **same** transaction and call `db.commit()`.
   - Concurrent/duplicate insert conflicts (`IntegrityError`) roll back and return `DUPLICATE`.
7. Only **after** `db.commit()` succeeds, call `await self._consumer.commit({tp: msg.offset + 1})`.

**Crash safety**:
- **Crash before `db.commit()`**: Neither business state nor idempotency row is persisted, and the Kafka offset is not committed. Redelivery reprocesses cleanly.
- **Crash after `db.commit()` but before `consumer.commit()`**: Kafka redelivers the message; step 4 detects `(consumer_group, event_id)` in `consumer_processed_events`, skips business logic, and commits the offset.

---

## 5. Retry, Dead-Letter Queue (`recon.dlq.events`), and Replay

- Transient handler exceptions retry up to `retry_limit` with bounded exponential backoff + jitter (`0.1 * 2^(attempt-1) + jitter`).
- On retry exhaustion, `_send_to_dlq` publishes a structured record to `recon.dlq.events` (keyed by `event_id`) containing:
  - `event_id`, `consumer_group`, `original_topic`, `original_partition`, `original_offset`, `failure_reason`, `retry_count`, `failed_at`, and `raw_payload`.
- Once published to `recon.dlq.events`, the consumer commits `{tp: msg.offset + 1}` on the original topic so the poison message does not cause an infinite retry loop.
- `ReconKafkaConsumer.replay_dlq_envelope(dlq_record)` re-validates `raw_payload` and executes `_execute_db_tx` with the original `(consumer_group, event_id)` idempotency guard intact.

---

## 6. Rebalance Handling & Health Reporting

- `_RebalanceTracker` (`ConsumerRebalanceListener`) updates `assigned_partitions` on `on_partitions_assigned` and `on_partitions_revoked`.
- `backend/app/main.py` starts `kafka_consumer_manager.start_all()` during FastAPI `lifespan` only when `settings.event_bus_mode == "kafka"`, and calls `stop_all()` on shutdown.
- `GET /api/system/health` (`backend/app/api/system.py`) includes `"consumers": kafka_consumer_manager.get_health()`, exposing per-group `consumer_group`, `topics`, `connected`, `status`, `last_processed_at`, `processed_count`, `duplicate_count`, `failed_count`, `dlq_count`, and `assigned_partitions`.

---

## 7. Verification & Test Results

| Check | Command / Environment | Result | Notes |
|---|---|---|---|
| Kafka consumer test suite | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests/test_kafka_consumers.py -v` | **PASS** (3 passed in 10.78s) | Envelope validation/DLQ, crash before/after commit + redelivery + DLQ replay, and real Kafka + PostgreSQL E2E pipeline with all 3 consumer groups & duplicate suppression. |
| Full backend suite (PostgreSQL 16.15 + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (42 passed in 31.47s) | Zero failures, zero skips. |
| Default backend suite (SQLite) | `backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (36 passed, 6 skipped in 7.80s) | 4 PG-only concurrency tests and 2 real-Kafka broker tests skipped by design when PG/Kafka env vars are unset. |
| Frontend production build | `npm run build` (`tsc -b && vite build`) | **PASS** (built in 2.59s) | Clean TypeScript & Vite bundle. |
| `backend/recon.db` preservation | `SELECT COUNT(*) FROM transactions` | **PASS** (`5` rows) | Existing INR demo database untouched. |

---

## 8. Known Limitations

1. **Single-broker local Kafka**: Validated against a single-node local KRaft broker on `127.0.0.1:9092` (`replication_factor=1`, 3 partitions per topic). Multi-broker replication, ACLs, and TLS/SASL are not yet provisioned.
2. **LLM key not configured**: In the test environment, `orchestrator.investigate` runs deterministic fallback RCA (`DETERMINISTIC_FALLBACK`) rather than live Gemini API calls.
3. **Simulated mode remains default**: `RECON_EVENT_BUS_MODE` defaults to `simulated`; Kafka producer/consumers only start when `RECON_EVENT_BUS_MODE=kafka` is explicitly set.
