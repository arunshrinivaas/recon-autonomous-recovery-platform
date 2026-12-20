# Performance & Reliability Characteristics

RECON is engineered for predictable low-latency event projection and safe concurrent execution rather than unthrottled parallelism.

## Key Design Decisions

1. **Per-Order Partition Ordering**: Events keyed by `order_number` guarantee sequential processing per order without cross-partition lock contention.
2. **Idempotent Event Projection**: `processed_events` deduplicates redelivered Kafka messages in O(1) indexed lookup before mutating incident or transaction state.
3. **Grace-Period Filtering**: Avoids expensive agent investigations on transient processing delays by waiting for configurable grace windows.
4. **PostgreSQL Row-Level Locking**: Prevents race conditions when multiple workers or operators attempt concurrent recovery execution on the same incident (`4 passed, 0 failed` in concurrency tests).
5. **Deterministic Fallback**: When `RECON_LLM_ROUTING_ENABLED=false`, causal RCA executes locally in milliseconds with zero external LLM API latency.
