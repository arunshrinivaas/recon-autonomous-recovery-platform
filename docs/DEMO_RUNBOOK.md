# RECON — Live Demonstration Runbook

## 1. Exact macOS Terminal Startup Commands

Open **two separate Terminal tabs** in `/Users/arun/Documents/E-Commerce Recovery Agent`.

**Tab 1 — Backend (FastAPI + Uvicorn on port 8000):**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
# Optional: export GEMINI_API_KEY="your-key"  # If omitted, RECON transparently uses DETERMINISTIC_FALLBACK
backend/.venv/bin/uvicorn backend.app.main:app --reload --port 8000
```

**Tab 2 — Frontend (React + Vite on port 5173):**
```bash
cd "/Users/arun/Documents/E-Commerce Recovery Agent"
npm run dev
```

- Frontend URL: `http://localhost:5173`
- Backend Health: `http://localhost:8000/api/health`
- Swagger API Docs: `http://localhost:8000/docs`

## 2. Demo Preparation Steps

1. Confirm `.env.local` has `VITE_DEMO_MODE=false` so the frontend talks to the live FastAPI backend.
2. Verify `http://localhost:8000/api/health` returns `{"status":"ok","environment":"DEMO","database":"connected"}`.
3. Open `http://localhost:5173/signin` and sign in with any operator email/password (e.g. `controller@recon.local` / `demo`).

## 3. Exact Demonstration Sequence & Expected Results

1. **System Health & Baseline (`/app`)**:
   - Observe the System Health strip: `Database: HEALTHY`, `Kafka (Simulated): DEGRADED`, `Outbox Worker`, `Investigation Engine: DETERMINISTIC_FALLBACK (CLOSED)` (or `LIVE_AI` if `GEMINI_API_KEY` is exported).
2. **Run 500-Transaction Scenario**:
   - Click **Run 500-Txn Scenario** on `/app`.
   - Expected metrics: `Transactions monitored: 500`, `Transactions requiring attention: 6`, `Recoveries awaiting approval: 6`, `Successfully recovered transactions: 0`.
   - Expected recent deployment shown: `orders-service v2.14.0 (a91c4e2) — DEGRADED`.
3. **Inspect Missing-Order Incident (`TXN-SIM-0495`)**:
   - Click **Review** on `TXN-SIM-0495`.
   - Verify **Specialist agent activity** lists all 5 agents (`database_investigator`, `log_investigator`, `kafka_investigator`, `deployment_investigator`, `rca_recovery_planner`) and `Mode: DETERMINISTIC_FALLBACK` (or `LIVE_AI_INVESTIGATION`).
   - Verify **Recovery Lifecycle** shows `Approval: PENDING`, `Execution: NOT_STARTED`, `Verification: PENDING`.
4. **Approve, Execute & Verify (`TXN-SIM-0495`)**:
   - Click **Approve recovery** -> confirm dialog.
   - Expected result: Backend records approval, executes idempotent `RECONSTRUCT_ORDER`, clears failed Kafka event, and independent verification transitions to `Approval: APPROVED`, `Execution: COMPLETED`, `Verification: VERIFIED`.
5. **Demonstrate Safety Guards**:
   - Open `TXN-SIM-0498` (`PENDING_PAYMENT`) -> confirm operation is `MONITOR_PENDING` and cannot be reconstructed as a paid order (`AWAITING_EXTERNAL_CONFIRMATION`).
   - Open `TXN-SIM-0499` (`AMOUNT_MISMATCH`) -> click **Reject recovery** -> confirm `Approval: REJECTED` and execution is blocked (`403`).
6. **Reset**:
   - Click **Reset** on `/app` to cleanly wipe and reset the database for the next run.

## 4. Recovery Safety Checks

- Unauthenticated execution returns `401 Unauthorized`.
- Execution before approval or with expired approval returns `403 Forbidden`.
- Replayed approvals return `409 Conflict`.
- Repeated `/execute` calls are idempotent (zero duplicate orders or events).
- `PENDING` and `REFUNDED` payments are blocked from paid-order reconstruction (`409 Conflict`).

## 5. Known Limitations

- **LLM Provider**: Without `GEMINI_API_KEY` / `GOOGLE_API_KEY`, the `InvestigationOrchestrator` uses `DETERMINISTIC_FALLBACK` (no live Gemini calls).
- **Kafka**: Events and consumer lag are simulated in SQLite (`kafka_events`) and explicitly labelled `Kafka (Simulated)`.
- **Browser Inspection**: Live Chrome DevTools DOM inspection was blocked on this host (`DevToolsActivePort` not active).

## 6. Troubleshooting Steps

- **Port 8000 already in use**: Check `lsof -i :8000` and terminate stale processes, or run `uvicorn` on `--port 8001` and update `vite.config.ts` proxy target.
- **Database schema mismatch**: Stop backend, run `rm -f backend/recon.db`, and restart `uvicorn` to recreate all tables cleanly.
- **Frontend shows "Unable to reach the RECON FastAPI backend"**: Confirm Tab 1 (`uvicorn`) is running on port `8000` and `.env.local` has `VITE_DEMO_MODE=false`.
