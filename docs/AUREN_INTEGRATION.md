# AUREN Integration

RECON integrates with **AUREN (`auren-commerce-platform`)** through a strictly bounded, decoupled event + API contract.

## Integration Contracts

1. **Inbound Domain Events (`auren.commerce.event.v1`)**:
   - Consumed from Kafka topic `auren.commerce.events.v1`.
   - Includes `order.created`, `payment.*`, `shipment.requested`, `shipment.failed`, and `shipment.retried`.
2. **Read-Only Diagnostic Lookups**:
   - `GET /api/v1/internal/recovery/orders/{order_number}` on AUREN provides authoritative order, payment, and shipment snapshots during RECON investigation.
3. **Bounded Recovery Execution**:
   - `POST /api/v1/internal/recovery/shipments/{order_number}/retry` on AUREN executes an idempotent shipment retry.
   - AUREN persists the retry and emits `shipment.retried` via its transactional outbox.
   - RECON consumes `shipment.retried`, projects the order to `SHIPPED`, marks verification `VERIFIED`, and transitions the incident to `RESOLVED`.

## Live Parity Evidence

In the integrated Podman deployment (`docs/FINAL_E2E_ACCEPTANCE_RESULTS.json`), the end-to-end `shipment.retried` recovery flow passed for order `AUR-2026-A9FEA4` (`incident_id: inc_e3de60e80aca`, `recovery_id: rec_7082893817c6`, `execution_status: COMPLETED`, `verification_status: VERIFIED`, `projected_order_status: SHIPPED`, `incident_status_after: RESOLVED`, `consumer_lag_after: 0`).
