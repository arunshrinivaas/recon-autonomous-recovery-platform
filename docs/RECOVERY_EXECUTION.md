# Recovery Execution & Independent Verification

RECON enforces strict idempotency, concurrency locking, and post-execution verification on every recovery action.

## Independent Verification Flow

```mermaid
sequenceDiagram
    participant Op as Operator
    participant API as RECON API
    participant Exec as Recovery Executor
    participant AUREN as AUREN Internal Recovery API
    participant Kafka as Kafka Topic
    participant Worker as RECON Worker & Verifier

    Op->>API: Approve Recovery Plan (rec_id)
    API->>Exec: Dispatch with Idempotency Key
    Exec->>AUREN: POST /api/v1/internal/recovery/shipments/{order}/retry (HMAC)
    AUREN-->>Exec: 200 OK (Retry Accepted)
    AUREN->>Kafka: Outbox publishes shipment.retried
    Kafka->>Worker: Consume shipment.retried
    Worker->>Worker: Project Order Status -> SHIPPED
    Worker->>Worker: Verify Recovery -> VERIFIED & Incident -> RESOLVED
```

## Concurrency & Idempotency Guarantees

- **Idempotency Keys**: Every recovery execution carries a deterministic `idempotency_key` so retries or duplicate operator clicks cannot execute the same remediation twice.
- **Database Row Locking**: In PostgreSQL mode, recovery execution acquires row-level locks (`FOR UPDATE`) to prevent concurrent workers from mutating the same recovery record simultaneously (verified by the 4-test PostgreSQL concurrency suite).
- **Independent Verification**: Execution completion (`COMPLETED`) is distinct from verification (`VERIFIED`); an incident only moves to `RESOLVED` after RECON observes the compensating domain event or confirmed downstream state.
