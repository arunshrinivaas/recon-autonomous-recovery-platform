# RECON — Task 5.7.5.1: Kafka Architecture Audit & Production Integration Readiness

## 1. Existing Event Architecture (Verified)

RECON currently implements a **transactional outbox** in SQL (`outbox_events` table, `backend/app/models/outbox.py`) paired with an in-process `asyncio` worker (`ContinuousMonitorWorker`, `backend/app/services/monitoring_worker.py`). Kafka itself is **simulated** using the `kafka_events` relational table (`backend/app/models/telemetry.py`), and `GET /api/system/health` (`backend/app/api/system.py`) explicitly labels this `"kafka_mode": "SIMULATED_SQLITE"`.

---

## 2. Producer & Consumer Inventory

| Component | File & Function | Role Today |
| :--- | :--- | :--- |
| **Transactional Outbox Producer** | `outbox_service.py` (`OutboxService.ingest_transaction`) | Atomically writes `Transaction` + `OutboxEvent` (`status='PENDING'`, unique `dedup_key`) in one DB transaction. |
| **Outbox Worker / Consumer** | `monitoring_worker.py` (`ContinuousMonitorWorker._run_loop`) & `outbox_service.py` (`claim_pending_events`, `process_event`) | Claims `PENDING` / expired `CLAIMED` rows (`FOR UPDATE SKIP LOCKED` on PG), runs `ReconciliationEngine`, creates deduplicated `Incident` rows, and dispatches `InvestigationOrchestrator`. |
| **Recovery Event Writer (Simulated)** | `recovery_executor.py` (`RecoveryExecutor._apply_mutation`) | Inserts `KafkaEvent(topic='order.created', status='CONSUMED', lag_count=0)` directly into SQL and clears prior `FAILED`/`LAGGING` rows for `txn.id`. |
| **Demo & Scenario Injectors** | `seed/demo_data.py`, `synthetic/scenarios.py` | Inserts `KafkaEvent` rows (`FAILED` / `LAGGING` / `CONSUMED`) for demonstration and testing. |
| **Kafka Investigator Tool (Read-Only)** | `agents/tools.py` (`inspect_kafka_events`) | Queries `kafka_events` scoped by `transaction_id`, `merchant_reference`, and `correlation_id`. |
| **System Health Reporter** | `api/system.py` (`get_system_health`) | Aggregates `lag_count` and `FAILED`/`LAGGING` counts from `kafka_events`. |

---

## 3. Current Simulated Kafka Limitations

1. **No Real Broker Transport**: Events are rows in `kafka_events`, not messages on Apache Kafka topics/partitions.
2. **No Consumer Group Offset Management**: No real partition assignment, rebalancing, or offset commits (`enable_auto_commit=False`).
3. **No Independent Downstream Consumers**: Order/fulfilment/notification consumers do not run as decoupled Kafka consumer groups.
4. **No Dead-Letter Topic (DLQ)**: Poison or malformed payloads cannot be routed to a DLQ topic.

---

## 4. Target 10-Step Event Lifecycle & Failure Windows

1. **Business transaction occurs** (`Transaction` persisted).
2. **Outbox event written atomically** (`OutboxEvent` in same PostgreSQL transaction).
3. **Publisher claims pending events** (`FOR UPDATE SKIP LOCKED`, `status='CLAIMED'`).
4. **Event published to Kafka** (`AIOKafkaProducer.send_and_wait` keyed by `correlation_id`/`merchant_reference`).
5. **Broker acknowledges publication** (`acks="all"`, `enable_idempotence=True`).
6. **Outbox event marked `PUBLISHED` / `PROCESSED`** in PostgreSQL.
   - *Failure Window A*: Publisher crashes after broker ACK (Step 5) but before DB update (Step 6) -> lease expires -> event is republished -> **duplicate delivery** handled by idempotent consumer.
7. **Consumer receives event** (`enable_auto_commit=False`).
8. **Consumer processes event** inside a PostgreSQL transaction.
9. **Consumer records idempotency state** (`dedup_key` / `event_id` unique constraint in DB).
   - *Failure Window B*: Consumer crashes after DB commit (Step 9) but before offset commit (Step 10) -> rebalance redelivers message -> consumer sees existing `event_id` and skips mutation safely.
10. **Consumer commits Kafka offset** (`await consumer.commit()`).

---

## 5. Proposed Kafka Architecture

- **Mode Flag**: `RECON_EVENT_BUS_MODE=simulated|kafka` (`simulated` default to preserve SQLite demo mode).
- **Client Library**: `aiokafka` (native `asyncio` integration matching FastAPI's event loop; no C-extension build issues on macOS/Linux).
- **Source of Truth**: PostgreSQL + Transactional Outbox remain the authoritative source of truth; Kafka is the decoupled transport layer.

---

## 6. Topic & Partition Design

Consolidate into **4 domain topics** (rather than one topic per micro-event) to preserve ordering per order/transaction:

| Topic | Partitions | Partition Key | Retention | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `recon.transactions.events` | `6` | `merchant_reference` / `correlation_id` | `7 days` | `TRANSACTION_INGESTED`, payment state updates |
| `recon.orders.events` | `6` | `merchant_reference` / `correlation_id` | `7 days` | `order.created`, `order.reconciled` |
| `recon.recoveries.events` | `6` | `merchant_reference` / `correlation_id` | `30 days` | Recovery execution & verification events |
| `recon.dlq.events` | `3` | `event_id` | `30 days` | Poison / unprocessable messages after max retries |

- **Consumer Groups**: `recon-reconciliation-cg`, `recon-fulfillment-cg`, `recon-dlq-monitor-cg`.

---

## 7. Delivery, Idempotency & Reliability Strategy

- **Delivery Semantics**: Practical **at-least-once delivery + idempotent consumers** (not claiming end-to-end exactly-once across DB + broker).
- **Schema Evolution**: Versioned JSON envelope (`schema_version`, `event_id`, `event_type`, `correlation_id`, `transaction_id`, `timestamp`, `payload`).
- **Retry & DLQ**: Transient handler errors retry with exponential backoff (up to 3 attempts); poison/deserialization errors are published to `recon.dlq.events` with error metadata and offset committed so partition lag does not stall.
- **Broker Unavailability**: Outbox events remain `PENDING` (or return to `PENDING` on `KafkaError` with `retry_count` increment) and replay automatically once the broker recovers.

---

## 8. Infrastructure Readiness (Verified)

- **Local Kafka**: `/opt/homebrew/bin/kafka-server-start` and `/opt/homebrew/bin/kafka-topics` are **installed**.
- **Java**: `OpenJDK 21.0.12.1` is **installed**.
- **Port `9092`**: A `java` process (`PID 789`) is **already listening** on port `9092`.
- **Docker**: `docker not found` (unavailable on this host; use local Homebrew KRaft Kafka instead).
- **Python Clients**: `aiokafka`, `confluent-kafka`, `kafka-python` are **NOT installed** in `backend/.venv`.

---

## 9. Recommended Implementation Phases (Task 5.7.5.2+)

1. **Phase A (Config & Driver)**: Install `aiokafka`, add `RECON_EVENT_BUS_MODE=simulated|kafka` and `RECON_KAFKA_BOOTSTRAP_SERVERS` to `config.py`. *Acceptance*: Simulated mode tests pass unchanged.
2. **Phase B (Outbox Publisher & Consumer)**: Implement `KafkaOutboxPublisher` and `KafkaReconciliationConsumer` with manual offset commits and `event_id` idempotency. *Acceptance*: Broker-backed E2E test publishes and consumes an event from local KRaft Kafka.
3. **Phase C (DLQ, Lag & Health)**: Wire `/api/system/health` to query real Kafka broker metadata/consumer lag when `kafka` mode is active, and add DLQ + broker-outage tests.
