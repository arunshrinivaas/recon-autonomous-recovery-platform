# RECON — Milestone 4.13.5: Evidence Integrity & Concurrency Hardening Report

**Final Verdict:** **PASS** — All four material findings from Milestone 4.13.4 (`AUD-413-4-01` through `AUD-413-4-04`) have been resolved, verified across both the deterministic SQLite suite (`122 passed, 9 skipped`) and an isolated real PostgreSQL + Apache Kafka Podman test run (`27 passed, 0 skipped` including all 9 previously skipped tests), plus AUREN contract tests (`1 passed`).

---

## 1. Root Causes & Fixes

### AUD-413-4-01 — Canonical Evidence Fingerprint
- **Root Cause**: `compute_evidence_version()` previously hashed only a boolean `has_auren_items` flag and excluded `Recovery` fields, inventory reservations, refunds, and shipments.
- **Fix (`backend/app/services/evidence_freshness.py`)**: Replaced with `build_canonical_evidence_snapshot()` + `compute_evidence_version()`, hashing an explicit allowlisted, PII-free, timestamp-free canonical JSON schema (`sort_keys=True`, SHA-256 `[:24]`):
  - `payment`: `{ payment_status, amount, currency, merchant_reference, correlation_id }`
  - `incident_type`
  - `orders`: sorted `[{ id, order_status, amount, currency }]`
  - `auren_items`: sorted normalized `[{ variant_id, quantity, unit_price_paise, line_total_paise, currency }]`
  - `auren_release_params`: `{ variant_id, requested_quantity }`
  - `inventory_reservations`: sorted `[{ id, sku, quantity, status }]`
  - `refunds`: sorted `[{ id, refund_amount, currency, status }]`
  - `shipments`: sorted `[{ id, order_id, shipment_status }]`
  - `recovery`: `{ id, operation_type, target, idempotency_key, proposed_action }`
  - `provenance`: `{ source_system, event_version }`
- **Recomputation**: `orchestrator.investigate()` computes `evidence_version` after `_ensure_recovery_plan()`, and `auren_projector._ensure_auren_recovery_target()` recomputes `evidence_version` after setting `target="auren_commerce_api"`.

### AUD-413-4-02 — Transactional Incident Locking
- **Root Cause**: `refresh_unresolved_incidents_on_evidence_change()` read `Incident` without row-level locking.
- **Fix (`backend/app/services/evidence_freshness.py`)**:
  - Queries unresolved incident IDs in deterministic ascending order (`Incident.id.asc()`).
  - Inside `db.begin_nested()` savepoints, acquires PostgreSQL `SELECT ... FOR UPDATE` locks in consistent order (`Incident` first, then `Recovery` ordered by `id.asc()`), re-reads `txn` and `inc`, checks `is_diagnosis_stale()`, invalidates unexecuted `APPROVED` records, and rolls back cleanly on failure.
  - Collects incidents requiring re-investigation and invokes `orchestrator.investigate()` after savepoint release.

### AUD-413-4-03 / Workstream 3 — Recovery Freshness & Approval Binding
- **Fix (`backend/app/services/evidence_freshness.py`, `backend/app/services/recovery_executor.py`)**:
  - Added `compute_recovery_binding_hash(recovery, evidence_version)` binding `incident_id`, `recovery_id`, `operation_type`, `target`, `idempotency_key`, `proposed_action`, and `evidence_version`.
  - `RecoveryExecutor.approve()` stores both `approved_evidence_version` and `approved_recovery_binding`.
  - `RecoveryExecutor.execute()` revalidates `is_diagnosis_stale()`, `approved_evidence_version`, and `approved_recovery_binding` under row lock (`409` if any changed).

### AUD-413-4-04 — Refund Permission Metadata
- **Root Cause**: `orchestrator._ensure_recovery_plan()` set `required_permission="recovery:refund_approve"` for `RETRY_REFUND`/`RECOMMEND_REFUND`, which was not in `ROLE_PERMISSIONS`.
- **Fix (`backend/app/agents/orchestrator.py`)**: Aligned `RETRY_REFUND` and `RECOMMEND_REFUND` `required_permission` to `"recovery:approve"` to match backend RBAC enforcement (`RECOVERY_APPROVER` / `ADMINISTRATOR` approve; `ADMINISTRATOR` / `FINANCIAL_OPERATIONS` execute; `VIEWER` blocked `403` on both).

---

## 2. Repeatable Isolated PostgreSQL & Kafka Test Workflow

Run against an ephemeral database (`recon_test_m4135`) on `e-commercerecoveryagent_postgres_1` and the existing `e-commercerecoveryagent_kafka_1` broker without touching `recon` or `auren` databases:

```bash
set -a && source .env.podman.local && set +a
podman exec e-commercerecoveryagent_postgres_1 psql -U "${POSTGRES_USER}" -d postgres -c "DROP DATABASE IF EXISTS recon_test_m4135;"
podman exec e-commercerecoveryagent_postgres_1 psql -U "${POSTGRES_USER}" -d postgres -c "CREATE DATABASE recon_test_m4135;"
podman run --rm --network e-commercerecoveryagent_default \
  -v "$(pwd)/backend/app:/app/backend/app:ro" \
  -v "$(pwd)/backend/tests:/app/backend/tests:ro" \
  -e RECON_ENVIRONMENT=DEVELOPMENT \
  -e RECON_DATABASE_MODE=postgresql \
  -e RECON_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/recon_test_m4135" \
  -e RECON_TEST_DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/recon_test_m4135" \
  -e RECON_EVENT_BUS_MODE=kafka \
  -e RECON_KAFKA_BOOTSTRAP_SERVERS=kafka:9092 \
  -e RECON_RUN_KAFKA_TESTS=1 \
  -e RECON_SESSION_SECRET="test_secret_m4135_must_be_32_plus_chars_long" \
  recon-backend:local sh -c "alembic upgrade head && PYTHONPATH=/app pytest backend/tests/test_pg_concurrency.py backend/tests/test_evidence_integrity_concurrency_m413_5.py backend/tests/test_kafka_producer.py backend/tests/test_kafka_consumers.py backend/tests/test_kafka_consumer_hardening.py backend/tests/test_e2e_autonomous_operations.py backend/tests/test_auren_integration_milestone2.py -q"
podman exec e-commercerecoveryagent_postgres_1 psql -U "${POSTGRES_USER}" -d postgres -c "DROP DATABASE IF EXISTS recon_test_m4135;"
```

---

## 3. Test Results

- **Full Deterministic RECON Suite (`PYTHONPATH=. backend/.venv/bin/pytest backend/tests -q`)**: **`122 passed, 9 skipped` in `27.06s`** (`0` failures).
- **Isolated Real PostgreSQL + Kafka Podman Suite (including all 9 previously skipped tests + M4.13.5)**: **`27 passed, 0 skipped` in `79.92s`**:
  - `test_pg_concurrency.py`: **4 passed** (PostgreSQL `FOR UPDATE SKIP LOCKED`, concurrent recovery execution idempotency, concurrent approval/rejection, concurrent verification).
  - `test_evidence_integrity_concurrency_m413_5.py`: **5 passed** on both SQLite and PostgreSQL (item/quantity fingerprint sensitivity, `operation_type`/`target` approval invalidation, volatile-field stability, savepoint rollback, refund RBAC for `VIEWER`/`FINANCIAL_OPERATIONS`/`RECOVERY_APPROVER`/`ADMINISTRATOR`).
  - `test_kafka_producer.py`: **PASS** (real Kafka broker).
  - `test_kafka_consumers.py`: **PASS** (real Kafka consumers & idempotency).
  - `test_kafka_consumer_hardening.py`: **PASS** (real Kafka hardening, rebalance, DLQ).
  - `test_e2e_autonomous_operations.py`: **PASS** (real PG + Kafka E2E).
  - `test_auren_integration_milestone2.py`: **PASS** (real PG + Kafka AUREN integration).
- **AUREN Contract Suite (`tests/test_milestone2_internal_recovery.py`)**: **`1 passed` in `1.16s`**.
