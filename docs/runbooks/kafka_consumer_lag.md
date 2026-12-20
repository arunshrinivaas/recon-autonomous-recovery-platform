# Runbook: Kafka Consumer Lag & Event Backlog

## Symptoms
- Consumer group lag exceeds threshold (`lag_count >= 50`) on `recon.transactions.events` or `recon.orders.events`.
- Downstream order creation or notification records are delayed while payment is already `SUCCEEDED`.

## Investigation Steps
1. Check `KafkaEvent` telemetry for `LAGGING` or `FAILED` status on the correlated `transaction_id` or `merchant_reference`.
2. Inspect `/api/system/health` consumer group lag, assigned partitions, and DLQ counts.
3. Verify whether an unrelated deployment is being blamed without matching error logs for the affected service.

## Safe Recovery
- Use `RETRY_DOWNSTREAM` after confirming no duplicate order was persisted.
- Verify consumer lag returns to `0` and `ConsumerProcessedEvent` records `COMPLETED`.
