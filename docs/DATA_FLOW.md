# RECON — Data Flow

1. **Ingestion**: `POST /api/transactions` or `/api/transactions/batch` atomically inserts a `Transaction` and an `OutboxEvent` (`PENDING`) in a single database transaction.
2. **Claim & Processing**: `ContinuousMonitorWorker` (or immediate API drain) claims `PENDING` (or stale `CLAIMED`) outbox events.
3. **Deterministic Validation**: `ReconciliationEngine` runs `TransactionMatcher` and `AnomalyDetector` using `Decimal` arithmetic—never sending routine transactions to an LLM.
4. **Incident & Auto-Investigation**: Discrepancies create deduplicated `Incident` records and automatically trigger `InvestigationOrchestrator.investigate(db, incident)`.
5. **Approval & Execution**: Operators review Explainable RCA, approve via `POST /api/recoveries/{id}/approve`, and execute idempotently via `POST /api/recoveries/{id}/execute`.
6. **Independent Verification**: `RecoveryExecutor.verify` checks payment state, order existence, amount/currency parity, duplicate orders, Kafka events, consumer lag, and DB health before marking `VERIFIED`.
