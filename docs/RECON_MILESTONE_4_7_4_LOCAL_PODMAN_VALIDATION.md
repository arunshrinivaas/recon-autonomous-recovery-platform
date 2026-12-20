# RECON — Milestone 4.7.4: Local Podman Configuration & Stack Validation

**Date:** 2026-12-19  
**Host:** Apple Silicon (`arm64`), `podman version 6.2.1`, `podman-compose version 1.6.0`, `podman-machine-default` (`libkrun`, 4 CPUs, 8 GiB RAM)  
**Final Status:** **PASS** (All ARM64 container images built, PostgreSQL + `pgvector` + Kafka KRaft + `recon-migrate` + `recon-api` + `recon-worker` + `recon-frontend` started, end-to-end Kafka + MCP STDIO + incident persistence verified across restarts, and `backend/recon.db` preserved untouched).

---

## 1. Deployment Blockers Identified & Resolved

1. **Local HTTP Cookie & AUREN `PRODUCTION` Blocker**:
   - `compose.yaml` previously defaulted to `RECON_ENVIRONMENT=PRODUCTION` and `RECON_COOKIE_SECURE=true`, which drops `Secure` cookies over `http://localhost:8080` and requires `https://` `RECON_AUREN_API_URL`.
   - **Fix**: Created [.env.podman.example](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/.env.podman.example) using `RECON_ENVIRONMENT=DEMO` with `RECON_DATABASE_MODE=postgresql`, `RECON_EVENT_BUS_MODE=kafka`, `RECON_COOKIE_SECURE=false`, `RECON_CORS_ORIGINS=http://localhost:8080,http://127.0.0.1:8080`, `RECON_AUREN_API_URL=` (explicitly blank), and `RECON_LLM_ROUTING_ENABLED=false` (0 OpenRouter quota used). `PRODUCTION` validation in `backend/app/config.py` remains untouched.
2. **`/api/ready` False 503 Under `RECON_RUNTIME_ROLE=api`**:
   - Live Podman execution revealed `recon-api` returned `503` on `/api/ready` because `RECON_RUNTIME_ROLE=api` intentionally does not start `kafka_publisher`, leaving `kafka_publisher.kafka_connected=False`.
   - **Fix**: Updated `readiness_check()` in [backend/app/main.py](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/app/main.py) so `runtime_role == "api"` probes TCP reachability to `RECON_KAFKA_BOOTSTRAP_SERVERS` directly.
3. **`podman-compose` `service_completed_successfully` & Shared Image Tag**:
   - `podman-compose 1.6.0` does not reliably honor `depends_on: recon-migrate: condition: service_completed_successfully`. Updated [compose.yaml](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/compose.yaml) to tag shared `localhost/recon-backend:local` and `localhost/recon-frontend:local` images, add explicit `CLUSTER_ID` for Kafka KRaft, and document explicit 2-step startup (`up -d postgres kafka` -> `run --rm recon-migrate` -> `up -d recon-api recon-worker recon-frontend`).
4. **Nginx Upstream DNS Caching on `recon-api` Restart**:
   - Restarting `recon-api` assigns a new Podman container IP, causing `recon-frontend` (`proxy_pass http://recon-api:8000`) to return `502` until `recon-frontend` is also restarted (`podman-compose restart recon-frontend`).

---

## 2. Local Secrets-Generation Procedure (Never Committed)

```bash
cp .env.podman.example .env.podman.local
python3 -c '
import secrets, pathlib
p = pathlib.Path(".env.podman.local")
txt = p.read_text()
txt = txt.replace("replace_with_local_pg_password", secrets.token_hex(16))
txt = txt.replace("replace_with_64_char_hex_session_secret", secrets.token_hex(32))
txt = txt.replace("replace_with_strong_local_admin_password", "ReconLocal!" + secrets.token_hex(8))
p.write_text(txt)
'
```
(`.env.podman.local` is excluded by both `.gitignore` and `.dockerignore`.)

---

## 3. Exact Podman Build, Startup & Health Commands

```bash
# 1. Build ARM64 images
podman build -t localhost/recon-backend:local -f Dockerfile.backend .
podman build -t localhost/recon-frontend:local -f Dockerfile.frontend .

# 2. Start PostgreSQL (pgvector) and Kafka (KRaft)
podman-compose --env-file .env.podman.local -f compose.yaml up -d postgres kafka

# 3. Run one-shot Alembic migrations (6d1f928e5cbb -> b4c9d1e2f301)
podman-compose --env-file .env.podman.local -f compose.yaml run --rm recon-migrate

# 4. Start API, dedicated Worker, and Frontend
podman-compose --env-file .env.podman.local -f compose.yaml up -d recon-api recon-worker recon-frontend

# 5. Verify health, readiness, metrics, and frontend
curl -fsS http://127.0.0.1:8080/api/health
curl -fsS http://127.0.0.1:8080/api/ready
curl -fsS http://127.0.0.1:8080/metrics | grep -E "^recon_"

# 6. Restart & Shutdown (if recon-api restarts, also restart recon-frontend to refresh Nginx DNS)
podman-compose --env-file .env.podman.local -f compose.yaml restart recon-api recon-worker recon-frontend
podman-compose --env-file .env.podman.local -f compose.yaml down
```

---

## 4. Live Podman Verification Results

| Check | Result | Evidence |
|---|---|---|
| **ARM64 Image Builds (`task-2818`, `task-2844`)** | **PASS** | `localhost/recon-backend:local` & `localhost/recon-frontend:local` built on `arm64`. |
| **PostgreSQL + `pgvector` + Kafka KRaft (`task-2827`)** | **PASS** | `postgres=healthy`, `kafka=healthy`. |
| **One-Shot Alembic Migrations (`task-2833`)** | **PASS** | Applied all 5 migrations (`6d1f928e5cbb` -> `b4c9d1e2f301` including `pgvector`). |
| **Health, Readiness, Frontend & Metrics** | **PASS** | `/api/health` (`200`), `/api/ready` (`200`, `database=connected`, `kafka=connected`, `runtime_role=api`, `ai_degraded=true`), `/` HTML (`200`), `/metrics` Prometheus exposition (`200`). |
| **E2E Auth, CSRF, Kafka & Worker Investigation** | **PASS** | Bootstrap admin login + `Origin`/`X-CSRF-Token` -> ingested `txn_1de8becfa3` (`ORD-PODMAN-8033b7`) -> `recon-worker` published & consumed via Kafka (`recon-incident-investigation`, `recon-analytics`, `recon-notifications`) -> MCP STDIO + deterministic fallback -> `inc_96c55a278aae` (`MISSING_ORDER`, `AWAITING_APPROVAL`). Zero OpenRouter quota consumed. |
| **Container Restart Persistence & Cleanup (`task-2859`)** | **PASS** | Restarted `recon-api`, `recon-worker`, `recon-frontend` -> `inc_96c55a278aae` persisted in `pg_data`; `podman-compose down` clean; `backend/recon.db` untouched (`5` transactions). |

---

## 5. Known Notes
- `/api/system/health` inside `recon-api` (`RECON_RUNTIME_ROLE=api`) currently reports `kafka_connected: false` / `overall_health: UNHEALTHY` because `kafka_publisher` runs in `recon-worker` rather than `recon-api` (whereas `/api/ready` accurately probes the Kafka broker).
- Restarting `recon-api` requires restarting `recon-frontend` so Nginx refreshes its cached upstream container IP.
