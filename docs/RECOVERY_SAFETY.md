# RECON — Recovery Safety

- **Read/Write Separation**: Investigation agents have zero write tools; only `RecoveryExecutor` mutates recovery state.
- **Backend Approval Enforcement**: Execution requires `approval_status == "APPROVED"`, an authenticated operator token, and a non-expired `approval_expires_at` timestamp. Replayed approvals return HTTP `409`.
- **Idempotency**: Every recovery has a unique `idempotency_key`. Repeated `/execute` calls return the completed recovery without creating duplicate orders or Kafka events.
- **Financial Guardrails**:
  - `Decimal` arithmetic only.
  - `PENDING` payments cannot be reconstructed as settled orders.
  - `REFUNDED` transactions cannot be recovered as paid orders.
- **Independent Verification**: Recovery success is never inferred from HTTP 200; `RecoveryExecutor.verify` independently validates database, Kafka, and health checks.
