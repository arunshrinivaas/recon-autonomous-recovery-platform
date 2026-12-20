# RECON — Incident Scenario Catalog (15 Controlled Scenarios)

Defined in `backend/app/synthetic/scenarios.py`:

1. `PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE` — Payment captured (`SUCCEEDED`), order rolled back; log + Kafka evidence.
2. `PAYMENT_GATEWAY_TIMEOUT` — Gateway timeout (`5120ms`), payment `PENDING`; protected from paid-order reconstruction.
3. `DUPLICATE_PAYMENT_CALLBACK` — PSP webhook retry without idempotency key.
4. `DUPLICATE_ORDER_EVENT` — Producer retry emitted duplicate `order.created` event.
5. `KAFKA_CONSUMER_LAG` — Consumer group lag (`lag_count=250`) delaying fulfilment.
6. `EVENT_PUBLICATION_FAILURE` — Outbox relay failed to publish `order.created`.
7. `DATABASE_CONNECTION_EXHAUSTION` — Connection pool saturation causing order write failure.
8. `DEPLOYMENT_CHECKOUT_REGRESSION` — Release `v2.18.0` (`checkout-api`) introduced IGST rounding mismatch.
9. `INVENTORY_RESERVATION_FAILURE` — SKU reservation lock failed after payment authorization.
10. `REFUND_PROCESSING_FAILURE` — Refund API returned `503` leaving refund `FAILED`.
11. `NOTIFICATION_SERVICE_OUTAGE` — SMS/WhatsApp gateway `502` after order persistence.
12. `RETRY_STORM` — Client retry loop amplifying `504` errors into duplicate references.
13. `STUCK_ORDER_STATE` — Order stuck in pending state despite settled UPI callback.
14. `PARTIAL_SERVICE_OUTAGE` — Availability zone degradation dropping 15% of order writes.
15. `DELAYED_PAYMENT_CONFIRMATION` — Delayed NPCI UPI collect callback leaving payment `PENDING`.
