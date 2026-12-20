# RECON — Indian E-Commerce Synthetic Production Data Architecture

## 1. Purpose & Non-Goals

RECON's synthetic data engine (`backend/app/synthetic/`) generates correlated, deterministic Indian e-commerce operational datasets (`INR`, GST, UPI/Cards/NetBanking/Wallets/COD, PIN codes, shipments, logs, Kafka events, deployments, and controlled failure scenarios).

- All records are explicitly tagged `is_synthetic=True` and `data_origin="SYNTHETIC"`.
- No private customer data or live PSP integrations are used.
- Generation is decoupled from backend startup and runs in background threads via `asyncio.to_thread` so the FastAPI event loop is never blocked.

## 2. Bounded-Memory Streaming Architecture

- **Chunked Bulk Inserts**: `SyntheticDataEngine` (`chunk_size=5000`) builds at most 5,000 rows per batch and inserts via SQLAlchemy Core `insert(Model)` before committing and clearing memory.
- **Deterministic Seeding**: `random.Random(seed)` ensures identical record generation, amounts, payment methods, and anomaly targets for any given `seed`.
- **Selective Investigation Dispatch**: Healthy baseline transactions are marked `PROCESSED` after deterministic parity construction; only qualifying anomaly scenarios enter `outbox_events` as `PENDING` and trigger `OutboxService` + `InvestigationOrchestrator`, avoiding 10k–1M LLM calls.
- **Ground-Truth Isolation**: Expected root causes are stored in `synthetic_scenario_ground_truth`, which is never exposed to the 5 specialist investigation tools.

## 3. CLI & API Integration

- **CLI**: `backend/.venv/bin/python -m backend.app.synthetic.cli generate --profile DEVELOPMENT --seed 20261218`
- **API**:
  - `POST /api/synthetic/generate` (non-blocking background job)
  - `GET /api/synthetic/status/{job_id}` (real-time progress & TPS)
  - `POST /api/synthetic/reset`
  - `GET /api/synthetic/scenarios`
