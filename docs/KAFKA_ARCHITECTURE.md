# Kafka Architecture

RECON consumes canonical commerce events from Kafka / Redpanda (`auren.commerce.events.v1`), projects them idempotently into its local store, and routes unrecoverable messages to a dead-letter topic.

## Kafka Event Processing & Projection

```mermaid
flowchart LR
    Topic["Kafka Topic: auren.commerce.events.v1"] --> Consumer["RECON Worker Consumer"]
    Consumer --> Dedup{"Event ID Already Processed?"}
    Dedup -->|"Yes"| Skip["Ack & Skip (Idempotent)"]
    Dedup -->|"No"| Validate{"Valid auren.commerce.event.v1 Schema?"}
    Validate -->|"No (Poison Message)"| DLQ["Dead-Letter Topic (DLQ)"]
    Validate -->|"Yes"| Project["Project Transaction & Order State"]
    Project --> Detect["Evaluate Incident Rules & Recovery Verification"]
    Detect --> Commit["Commit Kafka Offset"]
```

## Operational Guarantees

- **Partition Keying**: Events are keyed by `order_number`, preserving per-order causal ordering across retries and worker restarts.
- **Idempotency**: Processed `event_id` values are recorded transactionally so Kafka redeliveries or consumer rebalances never duplicate incidents or state transitions.
- **Dead-Letter Handling**: Malformed or schema-invalid payloads are routed to the DLQ without blocking healthy partitions.
- **Zero-Lag Verification**: Live Podman acceptance confirmed `consumer_lag_after: 0` following `shipment.retried` projection.
