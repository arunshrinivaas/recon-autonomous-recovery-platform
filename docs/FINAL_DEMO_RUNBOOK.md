# RECON — Final Demonstration Runbook

## 1. Environment & Startup Commands

Open **two separate Terminal tabs** in `/Users/arun/Documents/E-Commerce Recovery Agent`:

**Tab 1 — Backend (FastAPI + Uvicorn on `127.0.0.1:8000`):**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
# Optional: export GEMINI_API_KEY="your-key"  # Without a key, RECON runs in DETERMINISTIC_FALLBACK mode
backend/.venv/bin/uvicorn backend.app.main:app --reload --port 8000
```

**Tab 2 — Frontend (React + Vite on `http://localhost:5174`):**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
npm run dev
```

- Frontend UI: `http://localhost:5174`
- Backend Health: `http://127.0.0.1:8000/api/health`
- System Health: `http://127.0.0.1:8000/api/system/health`
- Swagger OpenAPI: `http://127.0.0.1:8000/docs`

## 2. Available API Endpoints

- `GET /api/health`, `GET /api/system/health`
- `POST /api/auth/login`
- `GET /api/dashboard/summary`
- `GET /api/transactions`, `GET /api/transactions/{id}`, `POST /api/transactions`, `POST /api/transactions/batch`, `POST /api/transactions/scan`
- `GET /api/incidents`, `GET /api/incidents/{id}`, `POST /api/incidents/{id}/investigate`, `GET /api/incidents/{id}/evidence`
- `GET /api/recoveries`, `POST /api/recoveries/{id}/approve`, `/reject`, `/execute`, `/verify`
- `POST /api/synthetic/generate`, `GET /api/synthetic/status/{job_id}`, `POST /api/synthetic/reset`, `GET /api/synthetic/scenarios`

## 3. Manual Browser Demonstration Walkthrough (13-Step Checklist)

1. Open `http://localhost:5174/signin` and sign in with any operator email/password.
2. Confirm `/app` loads with zero console errors or 404s.
3. Inspect the System Health strip: `Database (SQLITE): HEALTHY`, `Kafka (Simulated)`, `Worker (RUNNING)`, `Investigation Engine: DETERMINISTIC_FALLBACK`.
4. Select `SYNTHETIC: DEMONSTRATION (100k)` and click **Generate Synthetic** (or use `DEVELOPMENT (10k)` for an instant ~1s seed).
5. Observe live progress counter and automatic dashboard refresh (`100,000` monitored, `25` requiring attention).
6. Navigate to **Transactions** (`/app/transactions`) and filter by status.
7. Open an anomalous transaction (e.g., `MISSING_ORDER` or `KAFKA_CONSUMER_LAG`).
8. Verify **Verification summary**, **Specialist agent activity** (with `Mode: DETERMINISTIC_FALLBACK`), and **Investigation findings** render cleanly.
9. Verify **Recovery recommendation** displays operation, reason, risk, and `idempotency_reference`.
10. Click **Approve recovery** -> confirm dialog -> backend enforces approval and executes idempotently.
11. Observe **Recovery Lifecycle** strip transition to `APPROVED` / `COMPLETED` / `VERIFIED` and **ExecutionReport** appear.
12. Complete manual verification checkboxes if applicable and confirm **Audit history** / **Recovery activity** (`/app/activity`) reflects the verified state.
13. Click **Reset** on `/app` only when preparing for the next demonstration.

## 4. Known Limitations

- **LLM Provider**: Live Gemini API calls are **BLOCKED** without `GEMINI_API_KEY` / `GOOGLE_API_KEY`; `DETERMINISTIC_FALLBACK` is active and explicitly labelled.
- **Kafka**: Simulated in SQLite (`SIMULATED_SQLITE`), not connected to a live Kafka broker.
- **Browser Automation**: Live Chrome DevTools inspection was **BLOCKED** on this host (`DevToolsActivePort` inactive); perform the 13-step manual browser check above prior to live presentation.
