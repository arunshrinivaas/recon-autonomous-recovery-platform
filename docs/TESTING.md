# Testing & Acceptance Evidence

RECON's test suite validates incident detection, Kafka consumer idempotency, PostgreSQL concurrency safety, human-approval enforcement, and live AUREN integration.

## Observed Verification Results

From `docs/FINAL_E2E_ACCEPTANCE_REPORT.md` and `docs/FINAL_E2E_ACCEPTANCE_RESULTS.json`:

| Test Suite | Scope | Latest Observed Result |
|---|---|---|
| **RECON Integration, Lifecycle & Security** | Incident lifecycle, auth, RBAC, HMAC signing, Kafka projection | **28 passed, 4 skipped** |
| **PostgreSQL Concurrency-Isolated Suite** | Row-level locking & duplicate recovery prevention (`FOR UPDATE`) | **4 passed, 0 failed** |
| **Full SQLite Backend Suite** | Complete standalone SQLite unit + integration tests | **104 passed, 9 skipped** |
| **Live Podman `shipment.retried` E2E** | End-to-end AUREN -> Kafka -> RECON -> AUREN -> `RESOLVED` | **PASSED** (`consumer_lag_after: 0`) |
| **Frontend Build** | `npm run build` (`tsc -b && vite build`) | **Passed** |

## Running Tests Locally

```bash
cd backend
source .venv/bin/activate
pytest
```

```bash
npm run build
```
