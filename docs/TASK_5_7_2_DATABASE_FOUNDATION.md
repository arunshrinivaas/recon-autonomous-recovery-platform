# RECON — Task 5.7.2: Dual Database Foundation (SQLite + PostgreSQL)

## 1. New Dependencies & Installed Versions

Added to `backend/requirements.txt` and installed in `backend/.venv`:
- `alembic==1.20.1`
- `psycopg==3.3.10` (`psycopg-binary==3.3.10`)

---

## 2. Configuration Variables & Examples

Centralized in `backend/app/config.py` (`Settings` with `RECON_` prefix):

- `RECON_DATABASE_MODE`: `"sqlite"` (default) or `"postgresql"`. Unsupported values raise `ValidationError`.
- `RECON_DATABASE_URL`:
  - SQLite default: `sqlite:///./backend/recon.db`
  - PostgreSQL example: `postgresql+psycopg://<USER>:<PASSWORD>@<HOST>:5432/recon`
  - In `postgresql` mode, missing/non-PostgreSQL URLs raise `ValidationError` immediately—never silently falling back to SQLite.
- `RECON_DB_POOL_SIZE` (default `10`), `RECON_DB_MAX_OVERFLOW` (default `20`), `RECON_DB_POOL_RECYCLE` (default `1800`).
- `settings.safe_database_url()` masks passwords (`***`) before logging.

---

## 3. Startup Instructions

**SQLite (Default):**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
backend/.venv/bin/uvicorn backend.app.main:app --reload --port 8000
```

**PostgreSQL:**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
export RECON_DATABASE_MODE=postgresql
export RECON_DATABASE_URL="postgresql+psycopg://<USER>:<PASSWORD>@<HOST>:5432/recon"
backend/.venv/bin/alembic upgrade head
backend/.venv/bin/uvicorn backend.app.main:app --port 8000
```

---

## 4. Engine, Session Lifecycle & Test Isolation

- **Engine & Pooling (`backend/app/database.py`)**:
  - SQLite uses `check_same_thread=False` (and `StaticPool` for `:memory:`).
  - PostgreSQL configures `pool_pre_ping=True`, `pool_size`, `max_overflow`, and `pool_recycle`.
  - `get_db()` rolls back on unhandled exceptions and closes the session in `finally`.
- **Test Isolation (`backend/tests/conftest.py`)**:
  - `main.py`, `monitoring_worker.py`, and `synthetic.py` access `database.SessionLocal` and `database.engine` via module reference (`from backend.app import database`).
  - `db_session` calls `database.configure_database(test_engine)` with an isolated `:memory:` `StaticPool` engine and restores `original_engine` on teardown.
  - `client` temporarily disables `settings.seed_demo_on_startup` so `TestClient(app)` runs full lifespan without seeding or touching `backend/recon.db`.

---

## 5. Alembic Setup & Baseline Procedure

- Created `alembic.ini` and `backend/alembic/env.py` wired to `settings.database_url` and `Base.metadata` (importing all 18 models via `backend.app.models`) with `render_as_batch=True` for SQLite.
- To generate and inspect the baseline migration (without applying it to `backend/recon.db`):
```bash
backend/.venv/bin/alembic revision --autogenerate -m "baseline_recon_schema"
```

---

## 6. Validation Results

- **Pytest** (`backend/.venv/bin/python -m pytest backend/tests -v`): **30 passed, 0 failed** in 4.37s (0 warnings).
- **Frontend Build** (`npm run build`): `tsc -b && vite build` passed with 0 errors in 1.60s.
- **SQLite Preservation**: `backend/recon.db` remained untouched (`5` `INR` transactions preserved).
- **Alembic Metadata**: `Base.metadata.tables` verified at **18** models.
- **PostgreSQL Runtime**: `pg_isready` returned `/tmp:5432 - no response` (no local PostgreSQL server running); PostgreSQL runtime integration remains unverified until a PostgreSQL 15+ instance is available.

---

## 7. Known Limitations & Next Steps

1. No local PostgreSQL server was running during this task, so live PostgreSQL `alembic upgrade head` and runtime queries were not executed.
2. Next task (5.7.3): Generate baseline Alembic migration, add dialect-aware `FOR UPDATE (SKIP LOCKED)` row locking in `OutboxService` and `RecoveryExecutor`, and run live PostgreSQL integration tests.
