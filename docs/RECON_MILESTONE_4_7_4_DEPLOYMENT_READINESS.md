# RECON — Milestone 4.7.4: Podman-First Deployment Readiness

**Date:** 2026-12-19  
**Repository:** `/Users/arun/Documents/E-Commerce Recovery Agent`  
**Final Status:** **CONDITIONAL PASS** — All OCI container definitions, multi-stage Dockerfiles, Podman-compatible Compose stack, pinned Python lockfile, `.env.example`, and native integration suites (`103 passed` on PostgreSQL 16.15 + `pgvector` + real Kafka; `94 passed, 9 skipped` on SQLite; Vite build) are verified. Live `podman build` and `podman compose up` execution is **BLOCKED locally** because `podman` and `podman-compose` are not installed on this macOS host (`podman not found`).

---

## 1. Initial Audit Findings

1. **Container Runtime**: Neither `podman` / `podman-compose` nor `docker` is installed on the current host; PostgreSQL 16.15 and Apache Kafka run natively on `127.0.0.1:5432` and `127.0.0.1:9092`.
2. **Python Dependencies**: [backend/requirements.txt](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/requirements.txt) previously used `>=` ranges for 12 of 13 packages and omitted `python-dotenv`.
3. **Runtime Roles**: `RECON_RUNTIME_ROLE=api|worker|all` and `python -m backend.app.worker` are ready for split API/worker container orchestration.

---

## 2. Files Created or Modified

| File | Purpose |
|---|---|
| [backend/requirements.txt](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/requirements.txt) | Pinned exact verified versions (`fastapi==0.168.3`, `uvicorn==0.58.0`, `SQLAlchemy==2.1.10`, `google-adk==2.17.1`, `mcp==1.30.0`, `alembic==1.20.1`, `psycopg[binary]==3.3.10`, `pgvector==0.5.1`, `aiokafka==0.15.0`, `python-dotenv==1.2.4`, etc.). |
| [backend/requirements.lock](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/backend/requirements.lock) | Reproducible 68-package lockfile generated via `pip freeze --exclude-editable`. |
| [.dockerignore](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/.dockerignore) | Excludes `.git`, `.venv`, `node_modules`, `dist`, `backend/recon.db*`, `.env*`, and caches from container build context. |
| [Dockerfile.backend](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/Dockerfile.backend) | Multi-stage OCI `python:3.12-slim` image, installs `requirements.lock` into `/opt/venv`, non-root user `10001:10001`, `STOPSIGNAL SIGTERM`, `HEALTHCHECK` on `/api/ready`. |
| [Dockerfile.frontend](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/Dockerfile.frontend) | Multi-stage `node:20-alpine` (`npm ci && npm run build`) -> `nginxinc/nginx-unprivileged:1.27-alpine` running as non-root `101:101` on port `8080`. |
| [nginx.conf](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/nginx.conf) | Serves SPA static assets and proxies `/api/` and `/metrics` to `http://recon-api:8000`. |
| [compose.yaml](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/compose.yaml) | Podman-compatible Compose stack: `postgres` (`pgvector/pgvector:pg16`), `kafka` (KRaft `apache/kafka:3.9.0`), one-shot `recon-migrate` (`alembic upgrade head`), `recon-api` (`RECON_RUNTIME_ROLE=api`), `recon-worker` (`RECON_RUNTIME_ROLE=worker`), `recon-frontend` (`8080`), persistent `pg_data` & `kafka_data` volumes. |
| [.env.example](file:///Users/arun/Documents/E-Commerce%20Recovery%20Agent/.env.example) | Safe placeholder template with zero real secrets. |

---

## 3. Exact Podman Prerequisites & Deployment Commands

### Prerequisites (on Podman-enabled macOS/Linux host)
```bash
# macOS (Homebrew)
brew install podman podman-compose
podman machine init --cpus 4 --memory 6144
podman machine start
```

### Environment Setup & Stack Launch
```bash
cp .env.example .env
# Edit .env with strong POSTGRES_PASSWORD, RECON_SESSION_SECRET (>=32 chars),
# RECON_AUREN_API_URL (https://...), RECON_AUREN_SERVICE_TOKEN (>=16 chars), and API keys.

# Using Podman Compose (podman compose or podman-compose)
podman compose --env-file .env build
podman compose --env-file .env up -d
```

### Operational Procedures
- **Database Migration (One-Shot)**: `podman compose --env-file .env run --rm recon-migrate`
- **Health & Readiness**: `curl -fsS http://127.0.0.1:8080/api/health` and `curl -fsS http://127.0.0.1:8080/api/ready`
- **Prometheus Metrics**: `curl -fsS http://127.0.0.1:8080/metrics`
- **Logs**: `podman compose logs -f recon-api recon-worker`
- **Graceful Shutdown / Restart**: `podman compose down` (preserves `pg_data` and `kafka_data` volumes) / `podman compose up -d`
- **PostgreSQL Backup / Restore**:
  - Backup: `podman compose exec -T postgres pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" > recon_backup.sql`
  - Restore: `cat recon_backup.sql | podman compose exec -T postgres psql -U "$POSTGRES_USER" "$POSTGRES_DB"`

---

## 4. Verification Results

| Check | Result | Notes |
|---|---|---|
| **Python Dependency Consistency (`pip check`)** | **PASS** | `No broken requirements found.` (`requirements.txt` pinned, `requirements.lock` 68 lines). |
| **Compose YAML & Role Separation (`compose.yaml`)** | **PASS** | Verified 6 services (`postgres`, `kafka`, `recon-migrate`, `recon-api` with `api`, `recon-worker` with `worker`, `recon-frontend`). |
| **Full SQLite Suite (`task-2787`)** | **PASS** | **`94 passed, 9 skipped in 20.15s`** |
| **Full PostgreSQL 16.15 + Real `pgvector` + Real Kafka (`task-2788`)** | **PASS** | **`103 passed in 121.26s (0:02:01)`**, `no_leaked_mcp_processes` |
| **Frontend Production Build (`task-2787`)** | **PASS** | `tsc -b && vite build` in **`1.80s`** |
| **Demo DB Preservation (`task-2787`)** | **PASS** | `backend/recon.db` preserved (`5` transactions) |
| **Podman Image Build & Live Compose Stack** | **BLOCKED (Host Missing Podman)** | `podman` and `podman-compose` are not installed on this macOS host (`podman not found`); must be executed on a Podman-enabled device. |

---

## 5. Known Limitations
1. Live container image builds (`podman compose build`) and container-stack smoke tests (`podman compose up -d`, container restart persistence) could not be executed locally because `podman` is not installed on this host.
2. Offline `--no-index` lockfile install check against `/Users/arun/Library/Caches/pip` could not resolve `aiokafka==0.15.0` offline because that wheel was not cached locally; online `pip install -r backend/requirements.lock` inside `Dockerfile.backend` resolves from PyPI.
