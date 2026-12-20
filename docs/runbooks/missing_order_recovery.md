# Runbook: Missing Order After Confirmed Payment

## Symptoms
- Payment status is `SUCCEEDED` (`INR`), but no matching `Order` exists after the missing-order grace period.
- For AUREN transactions, `order_creation_failed` or `payment.succeeded` outbox payload contains the original cart `items` (`variant_id`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`).

## Investigation Steps
1. Confirm payment is `SUCCEEDED` (never reconstruct an order for `PENDING`, `FAILED`, or `REFUNDED` payments).
2. Verify original line-item context (`items` non-empty, `INR` currency, integer paise sum equals `amount_paise`).

## Safe Recovery
- If item context is valid and approved by an operator, execute `RECONSTRUCT_ORDER` with the original `idempotency_key`.
- If item context is missing or invalid (`HTTP 422`), execution transitions to `AWAITING_MANUAL_INTERVENTION` (`BLOCKED`); do not fabricate fallback items.
