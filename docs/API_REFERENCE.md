# API Reference

The RECON FastAPI backend exposes REST endpoints for operator authentication, dashboard metrics, incident investigation, recovery approval/execution, and system health. Interactive OpenAPI docs are available at `http://localhost:8001/docs`.

## Endpoint Summary

### Authentication (`backend/app/api/auth.py`)
- `POST /api/auth/login` — Authenticate operator and issue JWT access token.
- `GET /api/auth/me` — Return current authenticated operator identity.

### System & Health (`backend/app/api/system.py`)
- `GET /api/system/health` — Backend liveness and readiness (DB, Kafka consumer, LLM mode).

### Dashboard & Transactions (`backend/app/api/dashboard.py`, `transactions.py`)
- `GET /api/dashboard/summary` — Operational KPIs, open incidents, and recovery metrics.
- `GET /api/transactions` — List projected commerce transactions and lifecycle states.
- `GET /api/transactions/{order_number}` — Detailed projected timeline for a specific order.

### Incidents & Recovery (`backend/app/api/incidents.py`, `recovery.py`)
- `GET /api/incidents` — List incidents filtered by status, severity, or order reference.
- `GET /api/incidents/{incident_id}` — Full incident details, RCA evidence, and linked recovery plans.
- `POST /api/incidents/{incident_id}/investigate` — Trigger or re-run investigation.
- `POST /api/recovery/{recovery_id}/approve` — Operator approval of a proposed recovery plan.
- `POST /api/recovery/{recovery_id}/reject` — Operator rejection of a proposed recovery plan.
- `POST /api/recovery/{recovery_id}/execute` — Execute an approved recovery plan against AUREN.

### Synthetic Scenario Generator (`backend/app/api/synthetic.py`)
- `POST /api/synthetic/*` — Controlled local scenario seeding for isolated testing (disabled in production environments).
