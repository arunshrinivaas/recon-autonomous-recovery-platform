# RECON — Task 5.7.4: PostgreSQL Concurrency Safety & Transactional Correctness

## 1. Locking Strategy & Behavioral Differences

| Mechanism | PostgreSQL 16.15 | SQLite (Demo / Dev) |
| :--- | :--- | :--- |
| **Outbox Claiming (`OutboxService.claim_pending_events`)** | `SELECT ... FOR UPDATE SKIP LOCKED` inside one transaction; immediately commits `status='CLAIMED'`, `claimed_by`, `claimed_at` before any ADK/LLM calls. | Single-writer file lock; compatible `SELECT` + conditional update without PG-only `SKIP LOCKED` syntax. |
| **Recovery State Transitions (`RecoveryExecutor._lock_recovery`)** | `SELECT ... FOR UPDATE` on `recoveries.id` serializing `approve`, `reject`, `execute`, and `verify`. | Single-writer file lock; state re-validated inside transaction. |
| **Unresolved Incident Deduplication (`IncidentService.create_or_get_unresolved`)** | Enforced by partial unique index `ix_incidents_unresolved_unique` + `begin_nested()` `IntegrityError` recovery. | Enforced by application-level `SELECT` + `begin_nested()`. |

---

## 2. Outbox Claim Lifecycle & Crash Recovery

1. **Ingestion**: `Transaction` + `OutboxEvent` (`status='PENDING'`, unique `dedup_key`) committed atomically.
2. **Claiming**: Worker claims up to `limit` rows via `FOR UPDATE SKIP LOCKED`, sets `status='CLAIMED'`, `claimed_by=worker_id`, `claimed_at=utc_now()`, and commits—releasing all row locks before any investigation or LLM calls.
3. **Lease Expiry**: If a worker crashes while `CLAIMED`, any subsequent worker reclaims rows where `claimed_at < utc_now() - stale_seconds`.

---

## 3. Recovery State-Transition Design & Transaction Boundaries

- `approve` / `reject`: Acquires `FOR UPDATE` row lock on `Recovery`, validates `approval_status == 'PENDING'`, writes `AuditLog`, and commits. Concurrent approval/rejection races return `409 Conflict` to the losing session.
- `execute`: Acquires `FOR UPDATE` row lock on `Recovery`, returns idempotently if `execution_status == 'COMPLETED'`, enforces `approval_status == 'APPROVED'`, `approval_expires_at > now`, and all financial/currency/refund guards (`403`/`409`).
- **Savepoint Rollback & Verification**: Business mutations (`_apply_mutation`) run inside `with self.db.begin_nested():`; on failure, partial `Order`/`KafkaEvent` mutations roll back while `execution_status='FAILED'`, `checkpoint_json`, and `AuditLog` (`RECOVERY_EXECUTION_FAILED`) commit cleanly. On success, `_verify_locked` runs inside the **same locked transaction** before `commit()`, ensuring concurrent callers never observe `('COMPLETED', 'PENDING')`.

---

## 4. Hang Investigation & Root Cause Resolution

- **Hanging Test**: `test_pg_concurrent_approvals_and_approve_reject_race`
- **PostgreSQL Lock Evidence (`pg_stat_activity` / `pg_locks`)**: `pid 21395` was `idle in transaction` (`SELECT recoveries.id ...`) holding `AccessShareLock` on `recoveries`.
- **Root Cause**: Two test-level defects + one real concurrency race uncovered during validation:
  1. `test_pg_concurrency.py` called `[pool.submit(...).result(), pool.submit(...).result()]`, blocking on the first future's `.result()` before submitting the second thread to `ThreadPoolExecutor`, causing `threading.Barrier(2)` (without a timeout) to wait indefinitely.
  2. Threads opened a `SELECT` transaction (`db.get(Recovery, rid)`) *before* `barrier.wait()`.
  3. In `RecoveryExecutor.execute`, committing `COMPLETED` *before* calling `verify()` allowed a second concurrent caller waiting on `FOR UPDATE` to read `('COMPLETED', 'PENDING')`. Fixed via `_verify_locked()` inside the same locked transaction.

---

## 5. Concurrency Test Evidence (PostgreSQL 16.15, 2 Independent Workers/Operators, `threading.Barrier(2)`)

All **10** required scenarios passed in [backend/tests/test_pg_concurrency.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/tests/test_pg_concurrency.py):
1. Two workers claim same pending event -> `len(r1) + len(r2) == 1`.
2. Two workers claim batch of 10 concurrently (limit 5 each) -> 5 + 5 disjoint event IDs.
3. Expired lease (`claimed_at` 120s old) reclaimed safely by `recovery-worker`.
4. Two operators approve simultaneously -> `['ERR:409', 'OK']`.
5. Approve vs Reject race -> exactly 1 `OK`, 1 `ERR:409`.
6. Two simultaneous `execute` calls -> both return `('COMPLETED', 'VERIFIED')`; `Order` count = `1`, `KafkaEvent` count = `1`.
7. Retry after `FAILED` -> `('COMPLETED', 'VERIFIED')`.
8. Repeated `execute` after completion -> idempotent, `Order` count = `1`.
9. Injected mid-execution failure -> `execution_status == 'FAILED'`, `Order` count = `0`.
10. Two different recoveries execute concurrently -> both `('COMPLETED', 'VERIFIED')`.

---

## 6. Regression Results & Preservation

- **PostgreSQL 16.15 Full Suite** (`RECON_TEST_DATABASE_URL="postgresql+psycopg://..." pytest backend/tests -v`): **34 passed, 0 failed** in `33.65s`.
- **SQLite Default Suite** (`pytest backend/tests -v`): **30 passed, 4 PG-only skipped** in `17.25s`.
- **Frontend Production Build** (`npm run build`): `tsc -b && vite build` passed with 0 errors.
- **SQLite Demo DB**: `backend/recon.db` remained untouched (`5` `INR` transactions preserved).
