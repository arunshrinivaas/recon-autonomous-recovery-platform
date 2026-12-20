# RECON — Task 5.9.2: Persistent Authentication, RBAC & Application Security

## 1. Authentication Architecture

Task 5.9.2 replaces the process-local `ACTIVE_SESSIONS` stub in `backend/app/api/auth.py` with **database-backed operator identities** (`Operator`) and **server-managed opaque revocable sessions** (`OperatorSession`), delivered to browsers via `HttpOnly` cookies (`recon_session`) and protected against CSRF via double-submit + server-bound `csrf_token_hash` + `Origin` validation.

- **Password hashing**: Memory-hard `hashlib.scrypt` (`N=16384, r=8, p=1`, 16-byte `secrets.token_bytes(16)` salt) with constant-time `hmac.compare_digest` (`backend/app/services/auth_service.py`). Plaintext passwords are never stored or logged.
- **Account lockout & status**: `ACTIVE`, `DISABLED`, `LOCKED`. Five consecutive failed login attempts lock the account for 15 minutes (`locked_until`).
- **Bootstrap**:
  - `PRODUCTION` **never** seeds default operators. Initial admin creation uses explicit `RECON_BOOTSTRAP_ADMIN_EMAIL` and `RECON_BOOTSTRAP_ADMIN_PASSWORD` (rejecting unsafe defaults or passwords `< 12` chars).
  - `DEMO`/`TEST` (with `RECON_SEED_DEMO_ON_STARTUP=true`) seeds clearly-labelled non-production demo operators via `seed_demo_operators()`.

---

## 2. Database Schema & Alembic Migration

- Added `operators` and `operator_sessions` in [auth.py (models)](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/models/auth.py) and exported in [models/__init__.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/models/__init__.py).
- Migration [aa0a54aa2dad_add_operators_and_operator_sessions_.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/alembic/versions/aa0a54aa2dad_add_operators_and_operator_sessions_.py) applied to `recon_baseline_db` (`aa0a54aa2dad (head)`), preserving `ix_incidents_unresolved_unique`.
- Only `token_hash` and `csrf_token_hash` (SHA-256 / HMAC-SHA256) are stored in `operator_sessions`; raw tokens never touch the database or JavaScript.

---

## 3. Session Lifecycle

1. **Login (`POST /api/auth/login`)**: Rate-limited (`10/60s` per IP); verifies password hash and account status; issues `recon_session` (`HttpOnly`, `SameSite=Lax`, `Secure` in `PRODUCTION`, `path=/`) and `recon_csrf` (`HttpOnly=False` for double-submit header). Raw session token is **not** returned in JSON.
2. **Validation (`require_operator`)**: Hashes cookie (or CLI `Bearer` token), checks `revoked_at IS NULL`, `expires_at` (8h), `idle_expires_at` (60m sliding), and `Operator.status == "ACTIVE"`.
3. **Refresh (`GET /api/auth/me`)**: Restores operator profile on browser refresh from the `HttpOnly` cookie.
4. **Revocation**: `POST /api/auth/logout`, `POST /api/auth/change-password` (`PASSWORD_CHANGED`), `POST /api/auth/admin/operators/{id}/reset-password` (`ADMIN_PASSWORD_RESET`), and `PATCH /api/auth/admin/operators/{id}/status` (`ACCOUNT_DISABLED` / `ACCOUNT_LOCKED`) revoke sessions server-side across all backend instances.

---

## 4. Role & Permission Matrix

| Role | Permissions |
|---|---|
| `VIEWER` | `transactions:read`, `incidents:read`, `analytics:read`, `notifications:read`, `recovery:read`, `system:read`, `dlq:read` |
| `FINANCIAL_OPERATIONS` | `VIEWER` + `transactions:write`, `incidents:investigate`, `recovery:execute` |
| `RECOVERY_APPROVER` | `VIEWER` + `recovery:approve`, `recovery:reject` |
| `ADMINISTRATOR` | All permissions (`VIEWER` + `transactions:write`, `incidents:investigate`, `recovery:approve`, `recovery:reject`, `recovery:execute`, `system:admin`, `synthetic:manage`, `dlq:replay`) |

---

## 5. API Route Protection Matrix

| Endpoint(s) | Auth / Permission | Notes |
|---|---|---|
| `GET /api/health`, `POST /api/auth/login` | Public (`login` rate-limited `10/60s`) | Health probe & credential exchange |
| `GET /api/auth/me`, `POST /api/auth/logout`, `POST /api/auth/change-password` | `require_operator` (+ CSRF on POST) | `change-password` rate-limited `10/60s` |
| `POST /api/auth/admin/operators*` | `system:admin` + rate limit | Admin operator creation, status, password reset |
| `GET /api/dashboard/summary`, `GET /api/transactions*` | `transactions:read` | Authenticated read |
| `POST /api/transactions`, `/batch`, `/scan` | `transactions:write` | Authenticated ingestion/scan |
| `GET /api/incidents*` | `incidents:read` | Authenticated read |
| `POST /api/incidents/{id}/investigate` | `incidents:investigate` | Authenticated investigation |
| `GET /api/recoveries` | `recovery:read` | Authenticated read |
| `POST /api/recoveries/{id}/approve`, `/reject` | `recovery:approve`, `recovery:reject` + `30/60s` | Separated from `recovery:execute` |
| `POST /api/recoveries/{id}/execute`, `/verify` | `recovery:execute` + `30/60s` | `RecoveryExecutor` enforces `APPROVED` state & TTL |
| `GET /api/system/health` | `system:read` | Authenticated system health |
| `GET /api/system/analytics`, `/notifications` | `analytics:read`, `notifications:read` | Authenticated observability |
| `GET /api/system/dlq`, `POST /api/system/dlq/{id}/replay` | `dlq:read`, `dlq:replay` + `20/60s` | Authorized operator DLQ replay |
| `POST /api/demo/*`, `/api/synthetic/*` | `system:admin` / `synthetic:manage` | Blocked (`403`) in `PRODUCTION` |

---

## 6. CSRF, CORS, Security Headers & Production Fail-Closed Config

- **CORS (`backend/app/main.py`, `backend/app/config.py`)**: Wildcard `*` removed; `RECON_CORS_ORIGINS` allowlists explicit origins; `*` is rejected by `Settings` when credentials are enabled; methods and headers are explicitly restricted.
- **CSRF (`_verify_origin_and_csrf`)**: Cookie-authenticated `POST`/`PUT`/`PATCH`/`DELETE` requests must pass `Origin` allowlist verification AND `X-CSRF-Token` matching `OperatorSession.csrf_token_hash`.
- **Security headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Cache-Control: no-store` on `/api/*`, and `Strict-Transport-Security` in `PRODUCTION`.
- **Production fail-closed (`Settings.validate_all_settings`)**: `RECON_ENVIRONMENT=PRODUCTION` rejects `sqlite`, `simulated` event bus, `seed_demo_on_startup=True`, `debug=True`, empty/wildcard CORS, `cookie_secure=False`, missing/short `RECON_SESSION_SECRET` (`< 32` chars), and unsafe `bootstrap_admin_password`.

---

## 7. Security & Regression Test Results

| Check | Command | Result |
|---|---|---|
| Security auth, RBAC, CSRF, rate-limit & prod-config suite | `backend/.venv/bin/python -m pytest backend/tests/test_security_auth_rbac.py -v` | **PASS** (`5 passed in 1.70s`) |
| Full backend suite (PostgreSQL 16.15 + real Kafka) | `RECON_RUN_KAFKA_TESTS=1 RECON_TEST_DATABASE_URL="postgresql+psycopg://arun@127.0.0.1:5432/recon_isolated_test_db" backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`54 passed in 74.01s`, 0 failed, 0 skipped) |
| SQLite regression suite | `backend/.venv/bin/python -m pytest backend/tests -v` | **PASS** (`46 passed, 8 skipped in 15.60s`) |
| Frontend production build | `npm run build` (`tsc -b && vite build`) | **PASS** (`built in 8.30s`) |
| `backend/recon.db` preservation | `SELECT COUNT(*) FROM transactions` | **PASS** (`5` transactions preserved) |

---

## 8. Files Changed

- **Backend**: `backend/app/config.py`, `backend/app/models/auth.py`, `backend/app/models/__init__.py`, `backend/alembic/versions/aa0a54aa2dad_add_operators_and_operator_sessions_.py`, `backend/app/services/auth_service.py`, `backend/app/api/auth.py`, `backend/app/main.py`, `backend/app/api/recovery.py`, `backend/app/api/incidents.py`, `backend/app/api/transactions.py`, `backend/app/api/dashboard.py`, `backend/app/api/system.py`, `backend/app/api/synthetic.py`.
- **Frontend**: `src/types/recon.ts`, `src/api/client.ts`, `src/context/ReconContext.tsx`, `src/App.tsx`.
- **Tests**: `backend/tests/conftest.py`, `backend/tests/test_security_auth_rbac.py`, `backend/tests/test_database_foundation.py`, `backend/tests/test_transactions.py`, `backend/tests/test_incidents.py`, `backend/tests/test_end_to_end.py`, `backend/tests/test_indian_commerce_e2e.py`, `backend/tests/test_synthetic_engine.py`, `backend/tests/test_kafka_consumer_hardening.py`, `backend/tests/test_e2e_autonomous_operations.py`.

---

## 9. Known Limitations

1. **In-process rate limiter**: `SlidingWindowRateLimiter` is per-backend-instance; multi-instance production deployments should pair it with edge/reverse-proxy rate limiting (Nginx/Cloudflare/API Gateway) without needing Redis prematurely.
2. **Auth audit logging**: `admin_reset_password` logs structured `AUDIT_AUTH_EVENT` records to `recon.auth` rather than inserting into `audit_logs` (whose `incident_id` FK references `incidents.id`).
3. **Browser runtime**: Frontend auth cookie/CSRF and `<ProtectedRoute>` behavior was verified via TypeScript + Vite production build and backend cookie/CSRF integration tests; live browser click-through was not automated in this task.
