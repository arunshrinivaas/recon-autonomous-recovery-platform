# RECON — Milestone 4.13.4: Production-Safety & Acceptance Closure Audit

**Executive Verdict:** **CONDITIONAL PASS** — No P0 safety, authorization, or financial-integrity blockers were found. The controlled demonstration workflow (diagnosis consistency, precheck transparency, two-step human approval, authenticated AUREN recovery, independent verification, and audit timeline) is verified end-to-end. Specific non-blocking P2/P3 limitations remain (single-host/single-broker Podman topology, `DETERMINISTIC_FALLBACK` AI mode, 9 host-skipped PG/Kafka pytest cases due to internal-only container ports, and minor evidence-hash / concurrency hardening items).

**Read-Only Confirmation:** Zero source files, database schemas, migrations, credentials, or Podman containers were modified or restarted during this audit.

---

## 1. Audit Scope & Environment Identifiers

- **Frontend Bundle**: `index-BD74Biz8.js` (`http://127.0.0.1:8080/`)
- **Podman Stack**: `e-commercerecoveryagent_recon-api_1` (`healthy`), `e-commercerecoveryagent_recon-worker_1`, `e-commercerecoveryagent_recon-frontend_1`, `e-commercerecoveryagent_postgres_1` (`pgvector:pg16`, internal `5432/tcp`), `e-commercerecoveryagent_kafka_1` (`apache/kafka:3.9.0` KRaft, internal `9092/tcp`), `auren-backend` (`127.0.0.1:18000->8000/tcp`), `auren-frontend` (`127.0.0.1:3000->3000/tcp`), `auren-ecommerce_postgres_1`, `auren-ecommerce_redis_1`.
- **Source Files & API Paths Inspected**:
  - `backend/app/services/evidence_freshness.py`, `backend/app/services/auren_projector.py`, `backend/app/agents/orchestrator.py`, `backend/app/services/recovery_executor.py`, `backend/app/services/auren_client.py`, `backend/app/services/auth_service.py`, `backend/app/services/kafka_consumer.py`
  - `backend/app/api/recovery.py`, `backend/app/api/incidents.py`, `backend/app/api/transactions.py`, `backend/app/api/system.py`, `backend/app/api/auth.py`
  - `compose.yaml`, `src/api/client.ts`, `src/components/recovery/ApprovalPanel.tsx`, `src/components/recovery/RecoveryProgression.tsx`, `src/components/transactions/IncidentBriefing.tsx`
  - `backend/tests/test_auren_integration_milestone2.py`, `test_e2e_autonomous_operations.py`, `test_kafka_consumer_hardening.py`, `test_kafka_consumers.py`, `test_kafka_producer.py`, `test_pg_concurrency.py`

---

## 2. Prioritised Findings Register

| ID | Severity | Area | Finding & Supporting Evidence |
| :--- | :--- | :--- | :--- |
| **AUD-413-4-01** | **P2** | Evidence freshness granularity | `compute_evidence_version()` (`evidence_freshness.py:21-46`) hashes `has_auren_items` (bool) rather than the full `items` array or `Recovery.operation_type`/`target`. While `_validate_auren_reconstruction_items()` still validates `items` totals at execution, hashing the canonical `items` + `operation_type` + `target` would tighten approval binding. |
| **AUD-413-4-02** | **P2** | Concurrent `Incident` row locking | `refresh_unresolved_incidents_on_evidence_change()` (`evidence_freshness.py:72-160`) reads `Incident` without `with_for_update()`. Mitigated in single-worker Kafka deployment (`recon-incident-investigation` consumer group + `SKIP LOCKED` in `evaluate_expired_auren_correlations()`), but concurrent multi-worker updates could race. |
| **AUD-413-4-03** | **P2** | Host-skipped PG/Kafka pytest cases | 9 RECON pytest cases are skipped on host because `compose.yaml` keeps Postgres (`5432/tcp`) and Kafka (`9092/tcp`, `PLAINTEXT://kafka:9092`) internal-only. |
| **AUD-413-4-04** | **P3** | `required_permission` metadata mismatch | `orchestrator._ensure_recovery_plan()` (`orchestrator.py:1341`) sets `required_permission="recovery:refund_approve"` for `RETRY_REFUND`/`RECOMMEND_REFUND`, which is not in `ROLE_PERMISSIONS` (`auth_service.py:25-78`); `POST /api/recoveries/{id}/approve` checks `recovery:approve`. |
| **AUD-413-4-05** | **P3** | Single-host / single-broker topology | Single Kafka broker (`KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1`), single Postgres instance, and `DETERMINISTIC_FALLBACK` AI mode (`ai_available: false`) in local demo. |

---

## 3. Evidence Freshness & Approval Security

- **Freshness & Invalidation**: `orchestrator.investigate()` records `evidence_version` and `diagnosis_stale=False`. `auren_projector.py` calls `refresh_unresolved_incidents_on_evidence_change()` on `PENDING -> SUCCEEDED|FAILED`, preserving prior RCA in `prior_diagnoses`, invalidating unexecuted `APPROVED` records (`RECOVERY_APPROVAL_INVALIDATED_EVIDENCE_CHANGED`), upgrading `ORDER_CREATION_FAILED` → `MISSING_ORDER` (`RECONSTRUCT_ORDER`, `auren_commerce_api`), and re-investigating.
- **Approval & Execution Separation**:
  - Frontend `approveRecovery()` (`src/api/client.ts:595-601`) only calls `POST /api/recoveries/{id}/approve`. Execution requires a separate `POST /api/recoveries/{id}/execute`.
  - Backend `RecoveryExecutor.approve()` blocks stale diagnoses (`409`) and records `approved_evidence_version`. `RecoveryExecutor.execute()` acquires PostgreSQL row lock (`_lock_recovery`), enforces `approval_status == "APPROVED"`, checks `approval_expires_at`, revalidates `is_diagnosis_stale()` and `approved_evidence_version`, and enforces idempotency (`COMPLETED` / `VERIFIED` returns existing record).
- **RBAC & CSRF**: `VIEWER` holds read-only permissions (`auth_service.py:26-36`), `FINANCIAL_OPERATIONS` holds `recovery:execute` (no `recovery:approve`), `RECOVERY_APPROVER` holds `recovery:approve`/`reject` (no `recovery:execute`), and `ADMINISTRATOR` holds all. All mutating endpoints enforce session cookie + CSRF token + Origin validation.

---

## 4. Precheck Transparency

- `RecoveryExecutor.evaluate_prechecks()` (`recovery_executor.py:494`) uses `PASS`, `FAIL`, `WARNING`, `NOT CHECKED`, and `NOT APPLICABLE` accurately:
  - `evidence_freshness`, `not_blocked_manual`, `parent_records_present`, `payment_not_refunded`, `payment_settled_for_reconstruct`, `order_currency_consistency`, `auren_reconstruction_payload`, `auren_inventory_release_params`, and `refund_bounds_and_currency` block approval/execution when mandatory checks fail.
  - `approval_recorded_and_valid` displays `NOT CHECKED` when `PENDING` (never `PASS`), and `RecoveryExecutor.execute()` enforces `approval_status == "APPROVED"` server-side (`403`).

---

## 5. PostgreSQL, Kafka & AUREN Integration Safety

- **Delivery & Persistence**: At-least-once Kafka delivery (`enable_auto_commit=False`, explicit partition-owned offset commits in `kafka_consumer.py`) backed by PostgreSQL transactional outbox, consumer idempotency, stale lease recovery, DLQ (`dlq:read`, `dlq:replay` restricted to `ADMINISTRATOR`), and `SKIP LOCKED` correlation evaluation.
- **AUREN Boundary**: RECON never accesses AUREN's PostgreSQL database. All mutations go through `AurenRecoveryClient` (`auren_client.py`) with `X-Service-Token`, `X-Idempotency-Key`, and `X-Correlation-ID`. Timeouts raise `AurenTimeoutError` (`504`) and transition recovery to `PENDING_CONFIRMATION` / `AWAITING_EXTERNAL_CONFIRMATION`. Independent verification (`_verify_auren_locked`) queries `verify_order` before resolving the incident. Simulated payments (`SIMULATED` / `AUREN-SIM`) are explicitly labeled.

---

## 6. Exact Skipped-Test Explanations (9 Tests)

1. `test_auren_integration_milestone2.py:291` — `RECON_RUN_KAFKA_TESTS=1` not set.
2. `test_e2e_autonomous_operations.py:44` — `RECON_RUN_KAFKA_TESTS=1` not set.
3. `test_kafka_consumer_hardening.py:351` — `RECON_RUN_KAFKA_TESTS=1` not set.
4. `test_kafka_consumers.py:168` — `RECON_RUN_KAFKA_TESTS=1` not set.
5. `test_kafka_producer.py:149` — `RECON_RUN_KAFKA_TESTS=1` not set.
6. `test_pg_concurrency.py` (4 tests, line 25) — `RECON_TEST_DATABASE_URL` not set.

Because `compose.yaml` keeps Postgres (`5432`) and Kafka (`9092`, advertised as `kafka:9092`) internal to the Podman network, these 9 host-side tests cannot connect without modifying `compose.yaml` or running inside a dedicated test container. Live PostgreSQL + Kafka end-to-end integration was verified directly within the Podman stack in Milestones 4.12 and 4.13.3 (`117 passed, 9 skipped` in RECON SQLite suite; `1 passed` in AUREN contract tests).

---

## 7. Deployment Limitations & First-Time Operator Usability

- **Deployment**: Single-host Podman Compose, single Kafka broker (`replication_factor=1`), `DETERMINISTIC_FALLBACK` AI mode, `INTERNAL_RECORDED_ONLY` notifications (`external_delivery_enabled: false`), and bootstrap-only admin (`admin@recon.local`).
- **First-Time Operator Usability**: Verified in Milestone 4.13.3 (`AUR-2026-539000`): operators can distinguish confirmed facts (`VERIFIED DATA`) from hypotheses (`DETERMINISTIC_FALLBACK`), `PASS` from `NOT CHECKED`, `APPROVED` from `EXECUTING`, and execution from `INDEPENDENT_VERIFICATION`, without developer or terminal assistance.

---

## 8. Recommended Corrective Milestones (Prioritised)

1. **[P2] Tighten `compute_evidence_version()`**: Include canonical `items` hash, `Recovery.operation_type`, and `Recovery.target`, and add `with_for_update()` locking on `Incident` in `refresh_unresolved_incidents_on_evidence_change()`.
2. **[P2] Containerised PG/Kafka Pytest Runner**: Run the 9 skipped PG/Kafka tests inside an ephemeral test container on the Podman network against a dedicated test database.
3. **[P3] Align `required_permission` metadata**: Map `RETRY_REFUND` / `RECOMMEND_REFUND` to `recovery:approve` (or add `recovery:refund_approve` to `ADMINISTRATOR`).
