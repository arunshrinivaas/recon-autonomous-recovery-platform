# Runbook: Payment State Contradiction

## Symptoms
- Conflicting terminal payment events (`payment.succeeded` vs `payment.failed`) arrive for the same `merchant_reference` / `provider_transaction_id`.
- Incident type is `PAYMENT_STATE_CONTRADICTION` with `requires_reconciliation = true`.

## Investigation Steps
1. Inspect `evidence_json.contradictory_events` to review both preserved event IDs and full envelopes.
2. Confirm the last trusted payment state was not overwritten.

## Safe Recovery
- **Hold all automatic financial recovery** (no order reconstruction or refund).
- Verify authoritative settlement status directly with the payment provider before manual resolution.
