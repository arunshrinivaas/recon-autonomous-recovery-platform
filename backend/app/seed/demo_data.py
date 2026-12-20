import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.outbox_service import OutboxService


def reset_all_data(db: Session) -> None:
    """Clear all operational and telemetry tables for a clean reproducible reset."""
    for model in (
        AuditLog,
        Recovery,
        Incident,
        OutboxEvent,
        ApplicationLog,
        KafkaEvent,
        DeploymentRecord,
        Order,
        Transaction,
    ):
        db.execute(delete(model))
    db.commit()


def seed_demo_data(db: Session) -> None:
    """Idempotent baseline demo seed (TXN-1001..TXN-1005) for fast startup."""
    base_time = datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)
    outbox = OutboxService(db)

    # Static demo seed conversion provenance (never used for live FX):
    # 1 USD = 92.3487 INR ($245 -> ₹22,625.43, $1,420 -> ₹1,31,135.15, $990 -> ₹91,425.21, $890 -> ₹82,190.34)
    # 1 EUR = 98.50 INR (€580.50 -> ₹57,179.25), 1 GBP = 116.20 INR (£389.50 -> ₹45,259.90)
    specs = [
        ("txn_1001", "pay_ind_demo_1001", "TXN-1001", "idem_demo_1001", Decimal("22625.43"), "INR", "SUCCEEDED", 0),
        ("txn_1002", "pay_ind_demo_1002", "TXN-1002", "idem_demo_1002", Decimal("131135.15"), "INR", "SUCCEEDED", 15),
        ("txn_1003", "pay_ind_demo_1003", "TXN-1003", "idem_demo_1003", Decimal("57179.25"), "INR", "PENDING", 30),
        ("txn_1004", "pay_ind_demo_1004", "TXN-1004", "idem_demo_1004", Decimal("45259.90"), "INR", "SUCCEEDED", 45),
        ("txn_1005", "pay_ind_demo_1005", "TXN-1005", "idem_demo_1005", Decimal("91425.21"), "INR", "SUCCEEDED", 60),
    ]
    for tid, pid, ref, idem, amt, cur, status, mins in specs:
        outbox.ingest_transaction(
            txn_id=tid,
            provider_transaction_id=pid,
            merchant_reference=ref,
            idempotency_key=idem,
            amount=amt,
            currency=cur,
            payment_status=status,
            created_at=base_time + timedelta(minutes=mins),
        )

    demo_orders = [
        Order(
            id="ord_1001",
            merchant_reference="TXN-1001",
            provider_transaction_id="pay_ind_demo_1001",
            idempotency_key="idem_demo_1001",
            amount=Decimal("22625.43"),
            currency="INR",
            order_status="PAID",
            created_at=base_time + timedelta(seconds=2),
        ),
        Order(
            id="ord_1004_a",
            merchant_reference="TXN-1004",
            provider_transaction_id="pay_ind_demo_1004",
            idempotency_key="idem_demo_1004",
            amount=Decimal("45259.90"),
            currency="INR",
            order_status="PAID",
            created_at=base_time + timedelta(minutes=45, seconds=2),
        ),
        Order(
            id="ord_1004_b",
            merchant_reference="TXN-1004",
            provider_transaction_id="pay_ind_demo_1004_dup",
            idempotency_key="idem_demo_1004_dup",
            amount=Decimal("45259.90"),
            currency="INR",
            order_status="PAID",
            created_at=base_time + timedelta(minutes=45, seconds=6),
        ),
        Order(
            id="ord_1005",
            merchant_reference="TXN-1005",
            provider_transaction_id="pay_ind_demo_1005",
            idempotency_key="idem_demo_1005",
            amount=Decimal("82190.34"),
            currency="INR",
            order_status="PAID",
            created_at=base_time + timedelta(minutes=60, seconds=2),
        ),
    ]
    for order in demo_orders:
        if db.get(Order, order.id) is None:
            db.add(order)

    # Seed correlated telemetry (logs, Kafka, deployment)
    if db.get(DeploymentRecord, "dep_orders_v214") is None:
        db.add(
            DeploymentRecord(
                id="dep_orders_v214",
                service_name="orders-service",
                version="v2.14.0",
                commit_sha="a91c4e2",
                status="DEGRADED",
                notes="Connection pool timeout regression introduced under burst load.",
                deployed_at=base_time + timedelta(minutes=10),
            )
        )
    if db.get(ApplicationLog, "log_1002_err") is None:
        db.add(
            ApplicationLog(
                id="log_1002_err",
                service_name="orders-service",
                level="ERROR",
                message="SQLTimeoutError: lock wait timeout exceeded while persisting order for TXN-1002",
                correlation_id="TXN-1002",
                transaction_id="txn_1002",
                timestamp=base_time + timedelta(minutes=15, seconds=3),
            )
        )
    if db.get(KafkaEvent, "kfk_1002_miss") is None:
        db.add(
            KafkaEvent(
                id="kfk_1002_miss",
                topic="order.created",
                consumer_group="fulfillment-consumer",
                event_id="evt_missing_1002",
                correlation_id="TXN-1002",
                transaction_id="txn_1002",
                status="FAILED",
                lag_count=14,
                error_detail="Event never published due to upstream order persistence failure.",
                timestamp=base_time + timedelta(minutes=15, seconds=4),
            )
        )

    db.commit()
    outbox.process_pending_batch(worker_id="startup-seed", limit=50, orchestrator=orchestrator)


def run_reproducible_demo_scenario(db: Session, total_transactions: int = 500) -> dict:
    """Seed 500 synthetic transactions (Requirement 12) and run autonomous monitoring."""
    reset_all_data(db)
    base_time = datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)

    # 1. Recent deployment
    db.add(
        DeploymentRecord(
            id="dep_orders_v214",
            service_name="orders-service",
            version="v2.14.0",
            commit_sha="a91c4e2",
            status="DEGRADED",
            notes="Introduced order-service persistence timeout on SKU lock.",
            deployed_at=base_time + timedelta(minutes=50),
        )
    )

    txns: list[Transaction] = []
    orders: list[Order] = []
    outbox_events: list[OutboxEvent] = []
    logs: list[ApplicationLog] = []
    kafka_events: list[KafkaEvent] = []

    # Bulk-create 500 synthetic transactions + atomic outbox events
    for i in range(1, total_transactions + 1):
        tid = f"txn_sim_{i:04d}"
        pid = f"ch_sim_{i:04d}"
        ref = f"TXN-SIM-{i:04d}"
        idem = f"idem_sim_{i:04d}"
        ts = base_time + timedelta(seconds=i * 10)
        # Base ₹11,543.59 (provenance: $125.00 @ 92.3487 INR/USD) + deterministic step
        amount = Decimal("11543.59") + Decimal(i % 50) * Decimal("100.00")
        currency = "INR"

        # Inject controlled anomalies on specific transactions:
        # 495-497: Missing order (order-service persistence failure)
        # 498: Pending payment
        # 499: Amount mismatch
        # 500: Duplicate order reference
        payment_status = "PENDING" if i == 498 else "SUCCEEDED"

        txns.append(
            Transaction(
                id=tid,
                provider_transaction_id=pid,
                merchant_reference=ref,
                idempotency_key=idem,
                amount=amount,
                currency=currency,
                payment_status=payment_status,
                created_at=ts,
                updated_at=ts,
            )
        )
        outbox_events.append(
            OutboxEvent(
                id=f"out_sim_{i:04d}",
                event_type="TRANSACTION_INGESTED",
                aggregate_type="transaction",
                aggregate_id=tid,
                dedup_key=f"txn_ingest:{pid}",
                payload_json=json.dumps({"transaction_id": tid}),
                status="PENDING",
                created_at=ts,
            )
        )

        if i <= 494:
            orders.append(
                Order(
                    id=f"ord_sim_{i:04d}",
                    merchant_reference=ref,
                    provider_transaction_id=pid,
                    idempotency_key=idem,
                    amount=amount,
                    currency=currency,
                    order_status="PAID",
                    created_at=ts + timedelta(seconds=1),
                )
            )
            kafka_events.append(
                KafkaEvent(
                    id=f"kfk_sim_{i:04d}",
                    topic="order.created",
                    consumer_group="fulfillment-consumer",
                    event_id=f"evt_sim_{i:04d}",
                    correlation_id=ref,
                    transaction_id=tid,
                    order_id=f"ord_sim_{i:04d}",
                    status="CONSUMED",
                    lag_count=0,
                    timestamp=ts + timedelta(seconds=2),
                )
            )
        elif i in (495, 496, 497):
            # Missing order + log exception + Kafka downstream failure
            logs.append(
                ApplicationLog(
                    id=f"log_sim_{i:04d}",
                    service_name="orders-service",
                    level="ERROR",
                    message=f"PersistenceTimeoutException: failed to commit order for {ref}",
                    correlation_id=ref,
                    transaction_id=tid,
                    timestamp=ts + timedelta(seconds=2),
                )
            )
            kafka_events.append(
                KafkaEvent(
                    id=f"kfk_sim_{i:04d}",
                    topic="order.created",
                    consumer_group="fulfillment-consumer",
                    event_id=f"evt_sim_fail_{i:04d}",
                    correlation_id=ref,
                    transaction_id=tid,
                    status="FAILED",
                    lag_count=12,
                    error_detail="Downstream consumer stalled waiting for missing order.created event.",
                    timestamp=ts + timedelta(seconds=3),
                )
            )
        elif i == 499:
            orders.append(
                Order(
                    id="ord_sim_0499",
                    merchant_reference=ref,
                    provider_transaction_id=pid,
                    idempotency_key=idem,
                    amount=amount - Decimal("20.00"),
                    currency=currency,
                    order_status="PAID",
                    created_at=ts + timedelta(seconds=1),
                )
            )
        elif i == 500:
            orders.append(
                Order(
                    id="ord_sim_0500_a",
                    merchant_reference=ref,
                    provider_transaction_id=pid,
                    idempotency_key=idem,
                    amount=amount,
                    currency=currency,
                    order_status="PAID",
                    created_at=ts + timedelta(seconds=1),
                )
            )
            orders.append(
                Order(
                    id="ord_sim_0500_b",
                    merchant_reference=ref,
                    provider_transaction_id="ch_sim_0500_dup",
                    idempotency_key="idem_sim_0500_dup",
                    amount=amount,
                    currency=currency,
                    order_status="PAID",
                    created_at=ts + timedelta(seconds=3),
                )
            )

    db.add_all(txns)
    db.add_all(orders)
    db.add_all(outbox_events)
    db.add_all(logs)
    db.add_all(kafka_events)
    db.commit()

    # Process all 500 outbox events deterministically + auto-investigate anomalies
    outbox = OutboxService(db)
    processed = outbox.process_pending_batch(
        worker_id="demo-scenario-worker",
        limit=total_transactions,
        orchestrator=orchestrator,
    )

    return {
        "transactions_seeded": total_transactions,
        "outbox_events_processed": processed,
        "discrepancies_injected": 6,
    }
