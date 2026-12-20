# RECON — Synthetic Data Dictionary

All synthetic tables carry `is_synthetic = True` and/or `data_origin = "SYNTHETIC"`.

| Table | Key Columns | Domain Role |
| :--- | :--- | :--- |
| `synthetic_customers` | `id`, `customer_code`, `city`, `state`, `pin_code` | Synthetic Indian buyer locations |
| `synthetic_merchants` | `id`, `merchant_code`, `business_name`, `gstin_synthetic`, `category`, `state` | Fictional Indian sellers |
| `transactions` | `id`, `provider_transaction_id`, `merchant_reference`, `correlation_id`, `amount` (`INR`), `payment_method`, `gateway_name`, `psp_bank`, `payment_status`, `response_time_ms` | Payment attempts & captures |
| `orders` | `id`, `merchant_reference`, `correlation_id`, `amount`, `order_status`, `payment_mode` (`PREPAID`/`COD`), `gst_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `shipping_state`, `shipping_pin` | Commerce order ledger |
| `order_items` | `id`, `order_id`, `sku`, `product_category`, `quantity`, `unit_price`, `gst_rate`, `gst_amount` | Line-item GST breakdown |
| `inventory_items` & `inventory_reservations` | `sku`, `available_qty`, `reserved_qty`, `correlation_id`, `status` | SKU stock & reservation locks |
| `refund_records` | `id`, `transaction_id`, `order_id`, `correlation_id`, `refund_amount`, `status` | Cancellation & refund lifecycle |
| `shipment_records` | `id`, `order_id`, `correlation_id`, `carrier`, `awb_synthetic`, `shipment_status`, `destination_pin` | Fulfilment & delivery tracking |
| `outbox_events`, `application_logs`, `kafka_events`, `deployment_history`, `service_metrics` | `correlation_id`, `transaction_id`, `status`, `lag_count`, `latency_ms` | Cross-system operational telemetry |
| `synthetic_scenario_ground_truth` | `scenario_id`, `scenario_type`, `ground_truth_root_cause`, `recovery_strategy`, `expected_verification_outcome` | Isolated evaluation ground truth |
