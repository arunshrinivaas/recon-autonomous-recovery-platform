# RECON — Synthetic Data Generation Benchmark

## 1. Measured Benchmarks (SQLite, `chunk_size=5000`, `seed=20261218`)

| Profile | Transactions | Scenarios Injected | Incidents Created & Investigated | Elapsed Time | Throughput (TPS) | Peak Python Memory (`tracemalloc`) | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **DEVELOPMENT** | `10,000` | `10` | `10` | `6.853s` | `1,459.3 TPS` | `28.39 MB` | **Measured** |
| **DEMONSTRATION** | `100,000` | `25` | `25` | `63.510s` | `1,574.6 TPS` | `28.34 MB` | **Measured** |
| **STRESS** | `1,000,000` | `30` (default) | `30` | ~`635s` (est.) | ~`1,575 TPS` (est.) | ~`28.4 MB` (O(1) chunked) | **Not run to completion** |

## 2. Key Observations

- **Bounded O(1) Memory**: Peak traced Python memory remained flat (`28.39 MB` at 10k vs `28.34 MB` at 100k), confirming 5,000-row chunked bulk inserts prevent memory growth.
- **Selective Investigation Overhead**: Out of 100,000 transactions in `DEMONSTRATION`, only the 25 qualifying scenario anomalies entered `outbox_events` as `PENDING` and triggered ADK multi-agent investigation—zero LLM calls were issued for the 99,975 healthy transactions.
