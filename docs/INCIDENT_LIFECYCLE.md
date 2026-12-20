# Incident Lifecycle

RECON models every operational anomaly through an explicit, auditable state machine from initial detection to independent verification and resolution.

## Incident-to-Recovery Lifecycle

```mermaid
stateDiagram-v2
    [*] --> DETECTED: Anomaly / Failure Event After Grace Period
    DETECTED --> INVESTIGATING: ADK / Deterministic RCA Started
    INVESTIGATING --> PLAN_PROPOSED: Bounded Action Plan Generated
    PLAN_PROPOSED --> APPROVED: Operator Approves Plan
    PLAN_PROPOSED --> REJECTED: Operator Rejects Plan
    APPROVED --> EXECUTING: Executor Dispatches Signed Action
    EXECUTING --> EXECUTED: AUREN Accepts Action
    EXECUTING --> EXECUTION_FAILED: Downstream Error / Timeout
    EXECUTED --> VERIFIED: Independent Verification Passed
    VERIFIED --> RESOLVED: Recovery Confirmed (e.g. shipment.retried)
```

## Grace-Period & Anti-Flapping Controls

- Transient delays (such as normal payment capture or carrier dispatch latency) do not immediately open incidents; RECON waits for configurable grace periods before transitioning an order anomaly into `DETECTED`.
- Duplicate failure events for the same `order_number` and failure class correlate into the existing open incident rather than creating duplicate tickets.
