import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app.models.indian_commerce import (
    InventoryReservation,
    OrderItem,
    RefundRecord,
    ScenarioGroundTruth,
    ServiceMetric,
    ShipmentRecord,
)
from backend.app.models.order import Order
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction

SCENARIO_CATALOG = [
    {
        "type": "PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE",
        "title": "Payment success followed by order persistence failure",
        "services": ["orders-service", "checkout-api", "postgres-orders"],
        "root_cause": "Orders service transaction rolled back due to lock timeout after payment capture succeeded.",
        "impact": "Customer debited in INR with no order record or fulfillment dispatch.",
        "recovery_strategy": "Reconstruct missing order record and emit order.created event.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "PAYMENT_GATEWAY_TIMEOUT",
        "title": "Payment gateway timeout",
        "services": ["payment-gateway-adapter", "IndiPay-SIM"],
        "root_cause": "Upstream PSP gateway timed out at 5,000ms leaving payment in PENDING state.",
        "impact": "Order creation paused awaiting deterministic settlement confirmation.",
        "recovery_strategy": "Monitor pending settlement window; do not treat as failed.",
        "approval_required": True,
        "verification": "AWAITING_EXTERNAL_CONFIRMATION",
    },
    {
        "type": "DUPLICATE_PAYMENT_CALLBACK",
        "title": "Duplicate payment callback",
        "services": ["payment-webhook-ingress", "orders-service"],
        "root_cause": "PSP webhook retry without idempotency key produced duplicate reference.",
        "impact": "Risk of double capture for single INR order.",
        "recovery_strategy": "Reconcile duplicate references and recommend refund for excess capture.",
        "approval_required": True,
        "verification": "AWAITING_EXTERNAL_CONFIRMATION",
    },
    {
        "type": "DUPLICATE_ORDER_EVENT",
        "title": "Duplicate order event",
        "services": ["orders-service", "kafka-broker"],
        "root_cause": "Producer retry emitted duplicate order.created event for same correlation_id.",
        "impact": "Downstream fulfillment consumer flagged duplicate order reference.",
        "recovery_strategy": "Deduplicate order reference and verify single canonical order.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "KAFKA_CONSUMER_LAG",
        "title": "Kafka consumer lag",
        "services": ["fulfillment-consumer", "kafka-broker"],
        "root_cause": "Consumer group lag spiked to 250+ messages after partition rebalance.",
        "impact": "Orders paid but shipment creation delayed.",
        "recovery_strategy": "Retry downstream Kafka consumer processing and verify lag=0.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "EVENT_PUBLICATION_FAILURE",
        "title": "Event publication failure",
        "services": ["orders-service", "outbox-relay"],
        "root_cause": "Outbox relay failed to publish order.created event to Kafka.",
        "impact": "Order persisted but downstream fulfilment never notified.",
        "recovery_strategy": "Replay eligible order.created event from outbox.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "DATABASE_CONNECTION_EXHAUSTION",
        "title": "Database connection exhaustion",
        "services": ["orders-service", "inventory-service"],
        "root_cause": "Hikari/SQLAlchemy connection pool saturated under flash-sale burst.",
        "impact": "Order persistence failed after UPI capture.",
        "recovery_strategy": "Reconstruct missing order after pool recovery.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "DEPLOYMENT_CHECKOUT_REGRESSION",
        "title": "Deployment-induced checkout regression",
        "services": ["checkout-api", "orders-service"],
        "root_cause": "Release v2.18.0 introduced GST rounding mismatch on inter-state IGST orders.",
        "impact": "Order total diverged from settled INR payment amount.",
        "recovery_strategy": "Reconcile order amount and recommend rollback of v2.18.0.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "INVENTORY_RESERVATION_FAILURE",
        "title": "Inventory reservation failure",
        "services": ["inventory-service", "orders-service"],
        "root_cause": "SKU reservation timed out after payment authorization.",
        "impact": "Payment captured but inventory lock failed.",
        "recovery_strategy": "Reconcile reservation and reconstruct order if stock available.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "REFUND_PROCESSING_FAILURE",
        "title": "Refund processing failure",
        "services": ["refunds-service", "BharatGate-SIM"],
        "root_cause": "Refund API returned 503 during batch settlement window.",
        "impact": "Cancelled order refund stuck in FAILED state.",
        "recovery_strategy": "Retry eligible refund request with idempotency key.",
        "approval_required": True,
        "verification": "AWAITING_EXTERNAL_CONFIRMATION",
    },
    {
        "type": "NOTIFICATION_SERVICE_OUTAGE",
        "title": "Notification service outage",
        "services": ["notification-service", "sms-gateway-sim"],
        "root_cause": "SMS/WhatsApp template gateway returned 502; order persisted but confirmation unsent.",
        "impact": "Customer unaware of successful order.",
        "recovery_strategy": "Retry downstream notification event.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "RETRY_STORM",
        "title": "Retry storm",
        "services": ["checkout-api", "payment-gateway-adapter"],
        "root_cause": "Aggressive client retry loop amplified 504 errors into duplicate references.",
        "impact": "Elevated latency and duplicate transaction references.",
        "recovery_strategy": "Deduplicate references and reconcile canonical transaction.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "STUCK_ORDER_STATE",
        "title": "Stuck order state",
        "services": ["orders-service", "fulfillment-consumer"],
        "root_cause": "Order remained in PAYMENT_PENDING despite SUCCEEDED UPI callback.",
        "impact": "Fulfilment blocked.",
        "recovery_strategy": "Reconcile order status to PAID and emit fulfillment event.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "PARTIAL_SERVICE_OUTAGE",
        "title": "Partial service outage",
        "services": ["orders-service", "shipping-service"],
        "root_cause": "Single availability zone degraded; 15% of order writes failed.",
        "impact": "Missing orders for captured UPI transactions.",
        "recovery_strategy": "Reconstruct missing orders and verify downstream consumption.",
        "approval_required": True,
        "verification": "VERIFIED",
    },
    {
        "type": "DELAYED_PAYMENT_CONFIRMATION",
        "title": "Delayed payment confirmation",
        "services": ["IndiPay-SIM", "payment-webhook-ingress"],
        "root_cause": "NPCI UPI collect callback arrived 4 minutes after checkout timeout.",
        "impact": "Payment settled while payment_status still recorded PENDING.",
        "recovery_strategy": "Monitor settlement and reconcile payment/order state.",
        "approval_required": True,
        "verification": "AWAITING_EXTERNAL_CONFIRMATION",
    },
]


def inject_scenario(
    db: Session,
    *,
    scenario_index: int,
    scenario_def: dict,
    txn: Transaction,
    order: Order | None,
    trigger_time: datetime,
) -> ScenarioGroundTruth:
    """Inject controlled correlated failure evidence for a scenario and store ground truth separately."""
    stype = scenario_def["type"]
    scen_id = f"SCEN-{scenario_index:03d}-{stype[:18]}"
    corr_id = txn.correlation_id or txn.merchant_reference

    # Inject scenario-specific database/payment/order anomaly
    if stype in (
        "PAYMENT_SUCCESS_ORDER_PERSISTENCE_FAILURE",
        "DATABASE_CONNECTION_EXHAUSTION",
        "INVENTORY_RESERVATION_FAILURE",
        "PARTIAL_SERVICE_OUTAGE",
    ):
        txn.payment_status = "SUCCEEDED"
        if order is not None:
            db.execute(delete(OrderItem).where(OrderItem.order_id == order.id))
            db.execute(delete(ShipmentRecord).where(ShipmentRecord.order_id == order.id))
            db.delete(order)
            order = None
    elif stype in ("PAYMENT_GATEWAY_TIMEOUT", "DELAYED_PAYMENT_CONFIRMATION"):
        txn.payment_status = "PENDING"
        txn.response_time_ms = 5120
        if order is not None:
            db.execute(delete(OrderItem).where(OrderItem.order_id == order.id))
            db.execute(delete(ShipmentRecord).where(ShipmentRecord.order_id == order.id))
            db.delete(order)
            order = None
    elif stype in ("DUPLICATE_PAYMENT_CALLBACK", "DUPLICATE_ORDER_EVENT", "RETRY_STORM"):
        txn.payment_status = "SUCCEEDED"
        if order is not None:
            dup_ord = Order(
                id=f"{order.id}_dup",
                merchant_reference=order.merchant_reference,
                provider_transaction_id=f"{txn.provider_transaction_id}_dup",
                idempotency_key=f"{order.idempotency_key}_dup",
                correlation_id=corr_id,
                customer_id=order.customer_id,
                merchant_id=order.merchant_id,
                amount=order.amount,
                currency=order.currency,
                order_status="PAID",
                payment_mode=order.payment_mode,
                gst_amount=order.gst_amount,
                shipping_state=order.shipping_state,
                shipping_pin=order.shipping_pin,
                is_synthetic=True,
                data_origin="SYNTHETIC",
                created_at=trigger_time + timedelta(seconds=3),
            )
            db.add(dup_ord)
    elif stype == "DEPLOYMENT_CHECKOUT_REGRESSION":
        txn.payment_status = "SUCCEEDED"
        if order is not None:
            order.amount = Decimal(txn.amount) - Decimal("18.00")
        db.add(
            DeploymentRecord(
                id=f"dep_{scen_id}",
                service_name="checkout-api",
                version="v2.18.0",
                commit_sha="d77a91c",
                status="DEGRADED",
                notes="GST inter-state IGST rounding regression affecting order totals.",
                deployed_at=trigger_time - timedelta(minutes=8),
            )
        )
    elif stype == "REFUND_PROCESSING_FAILURE":
        txn.payment_status = "FAILED"
        db.add(
            RefundRecord(
                id=f"ref_{uuid.uuid4().hex[:10]}",
                transaction_id=txn.id,
                order_id=order.id if order else None,
                correlation_id=corr_id,
                refund_amount=Decimal(txn.amount),
                currency="INR",
                reason="Customer cancellation refund failed at gateway",
                status="FAILED",
                is_synthetic=True,
            )
        )
    else:
        # KAFKA_CONSUMER_LAG, EVENT_PUBLICATION_FAILURE, NOTIFICATION_SERVICE_OUTAGE, STUCK_ORDER_STATE
        txn.payment_status = "FAILED" if stype == "STUCK_ORDER_STATE" else "SUCCEEDED"
        if order is not None and stype != "STUCK_ORDER_STATE":
            order.amount = Decimal(txn.amount) - Decimal("1.00")

    # Correlated application log
    db.add(
        ApplicationLog(
            id=f"log_{uuid.uuid4().hex[:10]}",
            service_name=scenario_def["services"][0],
            level="ERROR",
            message=f"[{stype}] {scenario_def['root_cause']} (corr={corr_id})",
            correlation_id=corr_id,
            transaction_id=txn.id,
            timestamp=trigger_time + timedelta(seconds=1),
        )
    )

    # Correlated Kafka event
    db.add(
        KafkaEvent(
            id=f"kfk_{uuid.uuid4().hex[:10]}",
            topic="order.created",
            consumer_group="fulfillment-consumer",
            event_id=f"evt_{scen_id}_{txn.id}",
            correlation_id=corr_id,
            transaction_id=txn.id,
            order_id=order.id if order else None,
            status="LAGGING" if stype == "KAFKA_CONSUMER_LAG" else "FAILED",
            lag_count=250 if stype == "KAFKA_CONSUMER_LAG" else 12,
            error_detail=scenario_def["root_cause"],
            timestamp=trigger_time + timedelta(seconds=2),
        )
    )

    # Correlated inventory reservation & service metric
    if stype == "INVENTORY_RESERVATION_FAILURE":
        db.add(
            InventoryReservation(
                id=f"res_{uuid.uuid4().hex[:10]}",
                sku="SKU-IND-001",
                order_id=order.id if order else None,
                correlation_id=corr_id,
                quantity=1,
                status="FAILED",
                is_synthetic=True,
            )
        )

    db.add(
        ServiceMetric(
            id=f"met_{uuid.uuid4().hex[:10]}",
            service_name=scenario_def["services"][0],
            latency_ms=4850,
            error_rate=0.18,
            status="DEGRADED",
            is_synthetic=True,
            recorded_at=trigger_time,
        )
    )

    gt = ScenarioGroundTruth(
        id=f"gt_{uuid.uuid4().hex[:10]}",
        scenario_id=scen_id,
        scenario_type=stype,
        title=scenario_def["title"],
        ground_truth_root_cause=scenario_def["root_cause"],
        affected_services_json=json.dumps(scenario_def["services"]),
        trigger_timestamp=trigger_time,
        affected_transaction_ids_json=json.dumps([txn.id]),
        affected_order_ids_json=json.dumps([order.id] if order else []),
        expected_business_impact=scenario_def["impact"],
        recovery_strategy=scenario_def["recovery_strategy"],
        approval_required=scenario_def["approval_required"],
        expected_verification_outcome=scenario_def["verification"],
    )
    db.add(gt)
    return gt
