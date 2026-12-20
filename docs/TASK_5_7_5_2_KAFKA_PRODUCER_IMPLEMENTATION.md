# RECON — Task 5.7.5.2: Real Kafka Producer & Transactional Outbox Publisher

## 1. Configuration & Dependencies

- **Package**: `aiokafka==0.15.0` added to `backend/requirements.txt` and installed in `backend/.venv`.
- **Environment Variables** (`backend/app/config.py`):
  - `RECON_EVENT_BUS_MODE`: `simulated` (default) | `kafka`
  - `RECON_KAFKA_BOOTSTRAP_SERVERS`: default `127.0.0.1:9092`
  - `RECON_KAFKA_CLIENT_ID`: default `recon-outbox-publisher`
  - `RECON_KAFKA_PUBLISH_TIMEOUT`: default `5.0` seconds
  - `RECON_KAFKA_RETRY_LIMIT`: default `3`
  - `RECON_KAFKA_TOPIC_PARTITIONS`: default `3`
  - `RECON_KAFKA_REPLICATION_FACTOR`: default `1` (local single-broker development)
- **Validation**: `kafka` mode rejects empty bootstrap servers, non-positive timeouts, or retry limits `< 1`, and never silently falls back to `simulated`.

---

## 2. Broker Verification & Topic Provisioning

- **Verified Local Broker**: Single-node KRaft Apache Kafka broker on `127.0.0.1:9092` (`node_id=1`, `controller_id=1`, `cluster_id=QbOsKPbWQHO0fapo_WjTnw`).
- **Provisioned Topics** (`backend/app/services/kafka_topics.py`, `ensure_recon_topics`):
  - `recon.transactions.events` (`TRANSACTION_*` events)
  - `recon.orders.events` (`ORDER_*` events)
  - `recon.recoveries.events` (`RECOVERY_*` events)
  - `recon.dlq.events` (`DLQ_*` events)
- **Stable Event Key Rule**: `select_event_key` uses `payload["transaction_id"] or event.aggregate_id or event.id` to preserve per-transaction partition ordering.

---

## 3. Event Envelope & Publisher Lifecycle

- **Envelope (`build_event_envelope`)**:
  `{event_id, event_type, schema_version ("1.0"), aggregate_id, transaction_id, correlation_id, occurred_at, payload}`.
- **Publisher (`backend/app/services/kafka_publisher.py`, `KafkaOutboxPublisher`)**:
  1. Claims `PENDING` / expired `CLAIMED` outbox rows via `OutboxService.claim_pending_events` (`FOR UPDATE SKIP LOCKED` on PostgreSQL) and immediately closes the DB session/locks.
  2. Publishes via `AIOKafkaProducer(..., acks="all", enable_idempotence=True)` with `asyncio.wait_for` timeout.
  3. Retries transient failures with exponential backoff + jitter (`0.4 * 2**attempt + random(0, 0.05)`).
  4. Marks `status='PUBLISHED'` and `processed_at` **only after** broker ACK; on retry exhaustion, marks `status='FAILED'` and increments `failed_publish_count`.
  5. On `stop()`, releases still-`CLAIMED` rows owned by `worker_id` back to `PENDING` and stops the producer.
- **Delivery Semantics**: At-least-once publication; `event_id` is preserved across crash/reclaim retries for idempotent consumer deduplication (Task 5.7.5.3).

---

## 4. Health Reporting (`GET /api/system/health`)

Reports truthful runtime telemetry:
- `event_bus_mode`, `kafka_connected` (reflects actual producer connectivity, not config alone), `publisher_status` (`RUNNING` / `STOPPED` / `SIMULATED`), `last_successful_publish_at`, `pending_outbox_count`, `failed_publish_count`, and `kafka_mode` (`APACHE_KAFKA` vs `SIMULATED_SQLITE`).

---

## 5. Verification Results & Known Limitations

- **Kafka Producer + Real Broker Tests** (`RECON_RUN_KAFKA_TESTS=1 pytest backend/tests/test_kafka_producer.py -v`): **5 passed** in `5.58s` (verified topic creation on `127.0.0.1:9092`, publish, and `AIOKafkaConsumer` round-trip).
- **SQLite Default Suite**: **34 passed, 5 skipped** (`RECON_RUN_KAFKA_TESTS` & `RECON_TEST_DATABASE_URL` gated) in `21.81s`; `backend/recon.db` untouched (`5` `INR` rows).
- **Frontend Production Build**: `tsc -b && vite build` passed with 0 errors in `8.16s`.
- **Known Limitations**:
  - Local broker is a single-node KRaft broker (`replication_factor=1`), which does not provide multi-broker HA replication.
  - Kafka consumers (idempotent consumption, manual offset commits, DLQ routing) are deferred to Task 5.7.5.3.
