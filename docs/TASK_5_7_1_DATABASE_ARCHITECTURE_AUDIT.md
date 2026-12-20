# RECON — Task 5.7.1: Database Architecture Audit & PostgreSQL Migration Readiness

## 1. Executive Summary

**Verified State**: RECON currently runs on **SQLAlchemy 2.1.10** with **SQLite 3.45.3** (`sqlite:///./backend/recon.db`). All 18 tables are initialized imperatively via `Base.metadata.create_all(bind=engine)` in `backend/app/main.py` (`lifespan`). Neither **Alembic** nor any PostgreSQL driver (`psycopg`, `psycopg2`, `asyncpg`) is currently installed in `backend/.venv`.

**Readiness Verdict**: Migration to PostgreSQL can proceed safely in phases **after** addressing 4 critical prerequisites:
1. Installing `psycopg[binary]` and `alembic` and creating a baseline Alembic migration.
2. Adding PostgreSQL row-level locking (`with_for_update(skip_locked=True)`) in `OutboxService.claim_pending_events` and `with_for_update()` in `RecoveryExecutor.approve` / `execute`.
3. Adding `pool_pre_ping=True` and explicit pool sizing in `backend/app/database.py` (`get_engine`).
4. Isolating `lifespan` / `SessionLocal` in `backend/tests/conftest.py` so `TestClient(app)` does not write to the global `backend/recon.db` during test runs.

---

## 2. Current Database Architecture & File References

- **Configuration**: `backend/app/config.py` (`Settings` with `RECON_` env prefix; `database_url: str = "sqlite:///./backend/recon.db"`, `seed_demo_on_startup: bool = True`).
- **Engine & Session**: `backend/app/database.py`:
  - `utc_now()`: returns `datetime.now(timezone.utc)`.
  - `get_engine(db_url)`: sets `connect_args={"check_same_thread": False}` when `url.startswith("sqlite")`, else `{}`. No `pool_pre_ping`, `pool_size`, or `max_overflow` configured.
  - `SessionLocal`: `sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)`.
  - `get_db()`: FastAPI dependency yielding `SessionLocal()`.
- **Initialization**: `backend/app/main.py` (`lifespan`): calls `Base.metadata.create_all(bind=engine)`, checks `Transaction` count, seeds baseline demo if `0`, and starts `monitor_worker`.
- **Direct `SessionLocal()` Consumers** (bypassing `get_db()`):
  - `backend/app/services/monitoring_worker.py` (`ContinuousMonitorWorker._run_loop`)
  - `backend/app/api/synthetic.py` (`_run_generation_thread`)
  - `backend/app/main.py` (`lifespan`, `health_check`)

---

## 3. Complete Model / Table Inventory (18 Tables)

| Table | Model File & Class | Key Constraints & Indexes | Monetary / Time / JSON Types |
| :--- | :--- | :--- | :--- |
| `transactions` | `models/transaction.py` (`Transaction`) | PK `id`, Unique `provider_transaction_id`, Index `ix_transactions_ref_status` | `Numeric(18, 4)`, `DateTime(timezone=True)` |
| `orders` | `models/order.py` (`Order`) | PK `id`, Index `ix_orders_merchant_ref_created` | `Numeric(18, 4)` (4 GST cols), `DateTime(timezone=True)` |
| `incidents` | `models/incident.py` (`Incident`) | PK `id`, FK `transaction_id -> transactions.id` (`CASCADE`), Index `ix_incidents_txn_type_status` | `Text` (`evidence_json`, `rca_json`, `agent_trace_json`), `DateTime(timezone=True)` |
| `recoveries` | `models/recovery.py` (`Recovery`) | PK `id`, FK `incident_id -> incidents.id` (`CASCADE`), Unique `idempotency_key` | `Text` (`checkpoint_json`, `before_state_json`, `after_state_json`), `DateTime(timezone=True)` |
| `audit_logs` | `models/audit.py` (`AuditLog`) | PK `id`, FK `incident_id -> incidents.id` (`CASCADE`) | `Text` (`details_json`), `DateTime(timezone=True)` |
| `outbox_events` | `models/outbox.py` (`OutboxEvent`) | PK `id`, Unique `dedup_key`, Index `ix_outbox_status_created` | `Text` (`payload_json`), `DateTime(timezone=True)` |
| `application_logs` | `models/telemetry.py` (`ApplicationLog`) | PK `id`, Indexes on `service_name`, `level`, `correlation_id`, `transaction_id`, `incident_id`, `timestamp` | `DateTime(timezone=True)` |
| `kafka_events` | `models/telemetry.py` (`KafkaEvent`) | PK `id`, Unique `event_id`, Index `ix_kafka_topic_status` | `DateTime(timezone=True)` |
| `deployment_history` | `models/telemetry.py` (`DeploymentRecord`) | PK `id`, Indexes on `service_name`, `deployed_at` | `DateTime(timezone=True)` |
| `synthetic_customers` | `models/indian_commerce.py` (`SyntheticCustomer`) | PK `id`, Unique `customer_code` | `DateTime(timezone=True)` |
| `synthetic_merchants` | `models/indian_commerce.py` (`SyntheticMerchant`) | PK `id`, Unique `merchant_code` | `DateTime(timezone=True)` |
| `order_items` | `models/indian_commerce.py` (`OrderItem`) | PK `id`, FK `order_id -> orders.id` (`CASCADE`) | `Numeric(18, 4)`, `Numeric(5, 2)` |
| `inventory_items` | `models/indian_commerce.py` (`InventoryItem`) | PK `id`, Unique `sku` | `DateTime(timezone=True)` |
| `inventory_reservations` | `models/indian_commerce.py` (`InventoryReservation`) | PK `id`, Indexes on `sku`, `order_id`, `correlation_id` | `DateTime(timezone=True)` |
| `refund_records` | `models/indian_commerce.py` (`RefundRecord`) | PK `id`, Indexes on `transaction_id`, `order_id`, `correlation_id`, `status` | `Numeric(18, 4)`, `DateTime(timezone=True)` |
| `shipment_records` | `models/indian_commerce.py` (`ShipmentRecord`) | PK `id`, FK `order_id -> orders.id` (`CASCADE`), Unique `awb_synthetic` | `DateTime(timezone=True)` |
| `service_metrics` | `models/indian_commerce.py` (`ServiceMetric`) | PK `id`, Index `service_name` | `Float` (`error_rate`), `DateTime(timezone=True)` |
| `synthetic_scenario_ground_truth` | `models/indian_commerce.py` (`ScenarioGroundTruth`) | PK `id`, Unique `scenario_id`, Index `ix_ground_truth_type` | `Text` (JSON lists), `DateTime(timezone=True)` |

---

## 4. SQLite-Specific Dependencies (Verified)

1. **`check_same_thread=False`** in `backend/app/database.py` (`get_engine`): explicitly guarded by `if url.startswith("sqlite")`.
2. **Imperative DDL (`Base.metadata.create_all`)** in `backend/app/main.py`: works on SQLite for initial creation, cannot evolve existing tables safely in production PostgreSQL.
3. **Unenforced Foreign Keys in SQLite**: SQLite does not enable `PRAGMA foreign_keys=ON` by default, whereas PostgreSQL **strictly enforces** all `FOREIGN KEY` constraints (`order_items.order_id`, `shipment_records.order_id`, `incidents.transaction_id`, `recoveries.incident_id`, `audit_logs.incident_id`).
4. **Timezone-Naive Datetimes on SQLite**: SQLite strips timezone offsets on read, requiring the defensive `.replace(tzinfo=now.tzinfo)` workaround in `RecoveryExecutor.execute` (`recovery_executor.py:124`). PostgreSQL `TIMESTAMPTZ` preserves `tzinfo=timezone.utc` natively.

---

## 5. Data-Integrity & Concurrency Risks Under PostgreSQL

1. **Outbox Worker Race Condition (`OutboxService.claim_pending_events`, `outbox_service.py:67`)**:
   - Currently executes a plain `SELECT ... LIMIT N` followed by updating `status = "CLAIMED"` and `commit()`. Under concurrent PostgreSQL workers, two workers can select the same `PENDING` rows before either commits.
   - **Recommendation**: Use `.with_for_update(skip_locked=True)` on PostgreSQL (`if db.bind.dialect.name == "postgresql"`).
2. **Approval / Execution Race Condition (`RecoveryExecutor.approve` & `execute`)**:
   - Currently reads `Recovery` without row locking. Concurrent `/approve` or `/execute` requests could race before `commit()`.
   - **Recommendation**: Re-fetch `Recovery` with `.with_for_update()` inside the transaction on PostgreSQL, backed by existing `UniqueConstraint` on `idempotency_key` and `Order.provider_transaction_id` checks.
3. **Incident Deduplication Race (`IncidentService.create_or_get_unresolved`)**:
   - Checks for existing unresolved `(transaction_id, incident_type)` via `SELECT` before `INSERT`. Under simultaneous workers, a partial unique index on PostgreSQL (`CREATE UNIQUE INDEX ... WHERE status IN ('OPEN', 'INVESTIGATING', 'AWAITING_APPROVAL')`) guarantees zero duplicate unresolved incidents.
4. **Missing FK Constraints on `OrderItem` / `ShipmentRecord` vs `scenarios.py`**:
   - Already fixed in Task 5.1 (`scenarios.py` deletes `OrderItem` and `ShipmentRecord` before `Order`), so PostgreSQL strict FK enforcement will succeed cleanly.

---

## 6. PostgreSQL Compatibility Assessment

- **Monetary Precision**: `Numeric(18, 4)` with `Decimal` is 100% compatible with PostgreSQL `NUMERIC(18, 4)`.
- **Timestamps**: `DateTime(timezone=True)` maps to PostgreSQL `TIMESTAMPTZ`.
- **JSON Fields**: Currently stored as `Text` (`json.dumps`/`json.loads`), which works identically on PostgreSQL `TEXT` (and can optionally be migrated to `JSONB` later without breaking app code).
- **Identifiers & Enums**: All PKs are `String(64)` and statuses are `String(32)` (no native PG `ENUM` types to complicate migrations).

---

## 7. Recommended SQLAlchemy Configuration Changes (`DATABASE_MODE`)

Support two profiles in `backend/app/config.py`:
- `RECON_DATABASE_MODE=sqlite` (default for demo/dev/tests): uses `RECON_DATABASE_URL` (default `sqlite:///./backend/recon.db`) with `connect_args={"check_same_thread": False}`.
- `RECON_DATABASE_MODE=postgresql`: requires `RECON_DATABASE_URL` (e.g., `postgresql+psycopg://user:pass@host:5432/recon`), configures `pool_pre_ping=True`, `pool_size=10`, `max_overflow=20`, `pool_recycle=1800`.

---

## 8. Alembic Migration Strategy

1. Add `alembic>=1.14.0` and `psycopg[binary]>=3.2.0` to `backend/requirements.txt`.
2. Initialize `backend/alembic/` (`alembic init backend/alembic`) pointing `sqlalchemy.url` to `settings.database_url` in `env.py`, with `render_as_batch=True` for SQLite `ALTER TABLE` compatibility.
3. Generate baseline migration (`alembic revision --autogenerate -m "baseline_recon_schema"`) covering all 18 models.
4. Add PostgreSQL-specific partial unique index on `incidents (transaction_id, incident_type)` for unresolved statuses in the migration (dialect-guarded).

---

## 9. Existing Data Preservation & Migration Strategy

- Keep `backend/recon.db` untouched as the SQLite demo database.
- Provide an idempotent CLI ETL utility (`python -m backend.app.db.migrate_sqlite_to_pg`) that reads from SQLite and bulk-inserts into PostgreSQL in topological FK order (`synthetic_customers`, `synthetic_merchants`, `transactions`, `orders`, `order_items`, `inventory_items`, `inventory_reservations`, `refund_records`, `shipment_records`, `incidents`, `recoveries`, `audit_logs`, `outbox_events`, `application_logs`, `kafka_events`, `deployment_history`, `service_metrics`, `synthetic_scenario_ground_truth`), preserving `Decimal` precision and UTC timestamps.

---

## 10. Testing Strategy for Both Engines

- **Verified Current State (`backend/tests/conftest.py`)**:
  - `db_session` uses isolated in-memory SQLite (`"sqlite://"`, `StaticPool`).
  - **Gap**: `client` fixture runs `TestClient(app)` whose `lifespan` calls `SessionLocal()` (touching global `backend/recon.db`!).
- **Recommended Dual-Engine Strategy**:
  - Isolate `lifespan` in tests (e.g. `RECON_TESTING=1` or monkeypatching `SessionLocal` in `conftest.py`).
  - Parameterize `db_session` via `RECON_TEST_DATABASE_URL`: default to SQLite `:memory:`, and when set to a PostgreSQL URL, run Alembic migrations once per session and wrap each test in a rolled-back transaction or truncate tables.
  - Add PostgreSQL-specific concurrency tests for `SKIP LOCKED` outbox claiming and concurrent `/approve` / `/execute` locking.

---

## 11. Identified Blockers & Prerequisites

1. **Missing Packages**: `alembic` and `psycopg[binary]` are not installed in `backend/.venv`.
2. **No Local PostgreSQL Instance Verified**: No PostgreSQL server connection was tested in this read-only audit.
3. **Concurrency Locking Missing**: `OutboxService.claim_pending_events` and `RecoveryExecutor` lack `FOR UPDATE (SKIP LOCKED)` for multi-worker PostgreSQL safety.
4. **Test Lifespan Coupling**: `conftest.py` `TestClient(app)` currently triggers `main.py` `lifespan` against global `SessionLocal()`.

---

## 12. Phased Implementation Plan & Acceptance Criteria

- **Phase A (Config & Drivers)**: Install `alembic` + `psycopg[binary]`, add `DATABASE_MODE=sqlite|postgresql` and pooling in `config.py`/`database.py`. *Acceptance*: SQLite tests pass unchanged; PG engine connects with `pool_pre_ping=True`.
- **Phase B (Alembic Baseline)**: Initialize Alembic, generate baseline migration for all 18 tables + partial unique index on PG. *Acceptance*: `alembic upgrade head` succeeds on empty SQLite and empty PostgreSQL.
- **Phase C (Concurrency Hardening)**: Add dialect-aware `with_for_update(skip_locked=True)` in `OutboxService` and `with_for_update()` in `RecoveryExecutor`. *Acceptance*: Concurrent worker & approval race tests pass on PostgreSQL.
- **Phase D (Data Migration & Dual-Engine CI)**: Implement SQLite-to-PostgreSQL ETL script and dual-engine `pytest` run. *Acceptance*: All 24+ tests pass on both SQLite and PostgreSQL.
