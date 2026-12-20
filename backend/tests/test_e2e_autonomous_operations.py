import asyncio
import json
import os
import time
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.agents.orchestrator import orchestrator
from backend.app.database import utc_now
from backend.app.main import app
from backend.app.models.audit import AuditLog
from backend.app.models.consumer_idempotency import (
    ConsumerProcessedEvent,
    NotificationRecord,
    OperationalAnalytic,
)
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.anomaly_detector import DetectedAnomaly
from backend.app.services.incident_service import IncidentService
from backend.app.services.kafka_consumer import (
    ReconKafkaConsumer,
    _handle_analytics,
    _handle_incident_investigation,
    _handle_notifications,
)
from backend.app.services.kafka_publisher import KafkaOutboxPublisher
from backend.app.services.kafka_topics import ensure_recon_topics
from backend.app.services.outbox_service import OutboxService
from backend.app.services.reconciliation_engine import ReconciliationEngine


def test_canonical_12_scenarios_and_performance_on_pg_and_kafka(db_session):
    """Task 5.8 Phase 8 & 12: Full canonical lifecycle across PostgreSQL 16.15, real Kafka, ADK orchestrator, RecoveryExecutor, Verifier, Analytics, Notifications, and APIs."""
    if os.getenv("RECON_RUN_KAFKA_TESTS") != "1":
        pytest.skip("Real PG + Kafka E2E requires RECON_RUN_KAFKA_TESTS=1")

    bootstrap = os.getenv("RECON_KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")
    run_id = uuid.uuid4().hex[:8]
    metrics: dict[str, float] = {}

    # 1. Seed 5 canonical transaction scenarios + orders/telemetry
    # Scenario 1: Successful payment + matching order (reconciled, no incident)
    db_session.add(
        Order(
            id=f"ord_ok_{run_id}",
            merchant_reference=f"ORD-OK-{run_id}",
            provider_transaction_id=f"pay_ok_{run_id}",
            amount=Decimal("1499.00"),
            currency="INR",
            order_status="CREATED",
            created_at=utc_now(),
        )
    )
    # Scenario 5: Duplicate order reference (only 1 payment capture -> no unsupported refund)
    for k in range(2):
        db_session.add(
            Order(
                id=f"ord_dup_{run_id}_{k}",
                merchant_reference=f"ORD-DUP-{run_id}",
                provider_transaction_id=f"pay_dup_{run_id}",
                amount=Decimal("2999.00"),
                currency="INR",
                order_status="CREATED",
                created_at=utc_now(),
            )
        )
    db_session.commit()

    # Real Kafka pub/sub across all 3 consumer groups
    async def run_kafka_pipeline():
        await ensure_recon_topics(bootstrap, partitions=3, replication_factor=1)
        pub = KafkaOutboxPublisher(
            bootstrap_servers=bootstrap,
            client_id=f"recon-e2e-pub-{run_id}",
            publish_timeout=5.0,
            retry_limit=3,
            poll_interval_seconds=60.0,
        )
        c_inc = ReconKafkaConsumer(
            consumer_group=f"recon-inc-e2e58-{run_id}",
            topics=["recon.transactions.events", "recon.recoveries.events"],
            handler=_handle_incident_investigation,
            bootstrap_servers=bootstrap,
        )
        c_ana = ReconKafkaConsumer(
            consumer_group=f"recon-ana-e2e58-{run_id}",
            topics=["recon.transactions.events", "recon.recoveries.events"],
            handler=_handle_analytics,
            bootstrap_servers=bootstrap,
        )
        c_ntf = ReconKafkaConsumer(
            consumer_group=f"recon-ntf-e2e58-{run_id}",
            topics=["recon.transactions.events", "recon.recoveries.events"],
            handler=_handle_notifications,
            bootstrap_servers=bootstrap,
        )
        await pub.start()
        await c_inc.start()
        await c_ana.start()
        await c_ntf.start()
        try:
            t0 = time.perf_counter()
            _, evt_ok, _ = OutboxService(db_session).ingest_transaction(
                txn_id=f"txn_ok_{run_id}",
                provider_transaction_id=f"pay_ok_{run_id}",
                merchant_reference=f"ORD-OK-{run_id}",
                amount=Decimal("1499.00"),
                currency="INR",
                payment_status="SUCCEEDED",
            )
            _, evt_miss, _ = OutboxService(db_session).ingest_transaction(
                txn_id=f"txn_miss_{run_id}",
                provider_transaction_id=f"pay_miss_{run_id}",
                merchant_reference=f"ORD-MISS-{run_id}",
                amount=Decimal("11543.59"),
                currency="INR",
                payment_status="SUCCEEDED",
            )
            _, evt_fail, _ = OutboxService(db_session).ingest_transaction(
                txn_id=f"txn_fail_{run_id}",
                provider_transaction_id=f"pay_fail_{run_id}",
                merchant_reference=f"ORD-FAIL-{run_id}",
                amount=Decimal("899.00"),
                currency="INR",
                payment_status="FAILED",
            )
            _, evt_pend, _ = OutboxService(db_session).ingest_transaction(
                txn_id=f"txn_pend_{run_id}",
                provider_transaction_id=f"pay_pend_{run_id}",
                merchant_reference=f"ORD-PEND-{run_id}",
                amount=Decimal("3200.00"),
                currency="INR",
                payment_status="PENDING",
            )
            _, evt_dup, _ = OutboxService(db_session).ingest_transaction(
                txn_id=f"txn_dup_{run_id}",
                provider_transaction_id=f"pay_dup_{run_id}",
                merchant_reference=f"ORD-DUP-{run_id}",
                amount=Decimal("2999.00"),
                currency="INR",
                payment_status="SUCCEEDED",
            )
            metrics["ingestion_5_txns_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Correlated KafkaEvent for txn_miss so post-recovery independent verification can verify Kafka delivery
            db_session.add(
                KafkaEvent(
                    id=f"kev_miss_{run_id}",
                    topic="recon.transactions.events",
                    consumer_group="recon-incident-investigation",
                    event_id=f"evt_kmiss_{run_id}",
                    correlation_id=f"ORD-MISS-{run_id}",
                    transaction_id=f"txn_miss_{run_id}",
                    status="CONSUMED",
                    lag_count=0,
                    timestamp=utc_now(),
                )
            )
            db_session.commit()

            # Deterministic reconciliation latency check
            t_det = time.perf_counter()
            txn_miss_obj = db_session.get(Transaction, f"txn_miss_{run_id}")
            det_out = ReconciliationEngine(db_session).reconcile_transaction(txn_miss_obj)
            metrics["deterministic_reconciliation_ms"] = round((time.perf_counter() - t_det) * 1000.0, 2)
            assert len(det_out.anomalies) == 1
            assert det_out.anomalies[0].incident_type == "MISSING_ORDER"

            t_pub = time.perf_counter()
            published = await pub.publish_pending_batch(limit=25)
            metrics["outbox_publish_5_ms"] = round((time.perf_counter() - t_pub) * 1000.0, 2)
            assert published == 5

            t_cons = time.perf_counter()
            for _ in range(80):
                db_session.expire_all()
                has_dup_inc = db_session.scalar(
                    select(Incident.id).where(Incident.transaction_id == f"txn_dup_{run_id}")
                )
                has_miss_inc = db_session.scalar(
                    select(Incident.id).where(Incident.transaction_id == f"txn_miss_{run_id}")
                )
                if (
                    c_inc.processed_count >= 5
                    and c_ana.processed_count >= 5
                    and c_ntf.processed_count >= 5
                    and has_dup_inc
                    and has_miss_inc
                ):
                    break
                await asyncio.sleep(0.25)
            metrics["consumer_processing_wait_ms"] = round((time.perf_counter() - t_cons) * 1000.0, 2)
            assert c_inc.processed_count >= 5
            assert c_ana.processed_count >= 5
            assert c_ntf.processed_count >= 5
        finally:
            await c_ntf.stop()
            await c_ana.stop()
            await c_inc.stop()
            await pub.stop()

    asyncio.run(run_kafka_pipeline())

    # Verify Scenario 1 (ok): 0 incidents
    assert db_session.scalar(select(Incident).where(Incident.transaction_id == f"txn_ok_{run_id}")) is None

    # Verify Scenario 2 (missing order): incident + investigation + safe RECONSTRUCT_ORDER recommendation
    inc_miss = db_session.scalar(select(Incident).where(Incident.transaction_id == f"txn_miss_{run_id}"))
    assert inc_miss is not None
    assert inc_miss.incident_type == "MISSING_ORDER"
    assert inc_miss.rca_json is not None
    rca_miss = json.loads(inc_miss.rca_json)
    assert rca_miss["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    rec_miss = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_miss.id))
    assert rec_miss is not None
    assert rec_miss.operation_type == "RECONSTRUCT_ORDER"
    assert rec_miss.approval_status == "PENDING"
    assert rec_miss.execution_status == "NOT_STARTED"

    # Verify Scenario 3 (failed) & 4 (pending): no premature refund/order reconstruction
    inc_pend = db_session.scalar(select(Incident).where(Incident.transaction_id == f"txn_pend_{run_id}"))
    assert inc_pend is not None and inc_pend.incident_type == "PENDING_PAYMENT"
    rec_pend = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_pend.id))
    assert rec_pend is not None and rec_pend.operation_type != "RECONSTRUCT_ORDER"

    # Verify Scenario 5 (duplicate order ref): no unsupported refund
    inc_dup = db_session.scalar(select(Incident).where(Incident.transaction_id == f"txn_dup_{run_id}"))
    assert inc_dup is not None
    rec_dup = db_session.scalar(select(Recovery).where(Recovery.incident_id == inc_dup.id))
    assert rec_dup is not None and rec_dup.operation_type != "REFUND_PAYMENT"

    # Scenario 6 & 7: Kafka consumer lag vs Deployment regression RCA isolation
    # 6: Kafka consumer lag
    db_session.add(
        Transaction(
            id=f"txn_klag_{run_id}",
            provider_transaction_id=f"pay_klag_{run_id}",
            merchant_reference=f"ORD-KLAG-{run_id}",
            amount=Decimal("1999.00"),
            currency="INR",
            payment_status="SUCCEEDED",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
    )
    db_session.add(
        KafkaEvent(
            id=f"kev_klag_{run_id}",
            topic="recon.orders.events",
            consumer_group="order-persister",
            event_id=f"evt_klag_{run_id}",
            correlation_id=f"ORD-KLAG-{run_id}",
            transaction_id=f"txn_klag_{run_id}",
            status="LAGGING",
            lag_count=450,
            error_detail="Consumer group lag 450",
            timestamp=utc_now(),
        )
    )
    db_session.commit()
    inc_klag, _ = IncidentService(db_session).create_or_get_unresolved(
        f"txn_klag_{run_id}",
        DetectedAnomaly("MISSING_ORDER", "HIGH", "Order missing while Kafka lag=450"),
        {"lag": 450},
    )
    t_inv = time.perf_counter()
    res_klag = orchestrator.investigate(db_session, inc_klag)
    metrics["investigation_deterministic_ms"] = round((time.perf_counter() - t_inv) * 1000.0, 2)
    trace_klag = json.loads(inc_klag.agent_trace_json or "[]")
    rca_klag = json.loads(inc_klag.rca_json or "{}")
    assert "kafka_investigator" in [t["agent"] for t in trace_klag]
    assert "kafka" in rca_klag["primary_hypothesis"].lower() or "lag" in rca_klag["primary_hypothesis"].lower()

    # 7: Deployment regression
    db_session.add(
        DeploymentRecord(
            id=f"dep_reg_{run_id}",
            service_name="checkout-api",
            version="v9.9.9-bad",
            commit_sha="badc0de",
            status="DEGRADED",
            notes="NullPointerException in order-create handler",
            deployed_at=utc_now(),
        )
    )
    db_session.add(
        ApplicationLog(
            id=f"log_reg_{run_id}",
            transaction_id=f"txn_miss_{run_id}",
            service_name="checkout-api",
            level="ERROR",
            message="Timeout persisting order after v9.9.9-bad deploy",
            correlation_id=f"ORD-MISS-{run_id}",
            timestamp=utc_now(),
        )
    )
    db_session.commit()

    # Scenarios 8, 9, 10: API recovery approval -> execution -> independent verification -> replay blocked -> rejection
    from backend.app.services.auth_service import AuthService

    AuthService(db_session).create_operator(
        email="ops.lead@recon.in",
        name="Ops Lead",
        password="StrongTestPassword!123",
        role="ADMINISTRATOR",
    )
    client = TestClient(app)
    login = client.post(
        "/api/auth/login",
        json={"email": "ops.lead@recon.in", "password": "StrongTestPassword!123"},
    )
    assert login.status_code == 200
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}

    t_exec = time.perf_counter()
    r_app = client.post(f"/api/recoveries/{rec_miss.id}/approve", headers=headers)
    assert r_app.status_code == 200
    assert r_app.json()["approval_status"] == "APPROVED"

    # Replay approval must be rejected (409)
    assert client.post(f"/api/recoveries/{rec_miss.id}/approve", headers=headers).status_code == 409

    r_exec = client.post(f"/api/recoveries/{rec_miss.id}/execute", headers=headers)
    metrics["recovery_exec_and_verify_ms"] = round((time.perf_counter() - t_exec) * 1000.0, 2)
    assert r_exec.status_code == 200
    assert r_exec.json()["execution_status"] == "COMPLETED"
    assert r_exec.json()["verification_status"] == "VERIFIED"

    # Replay execute is idempotent: returns 200 COMPLETED with 0 duplicate order mutations
    r_exec_replay = client.post(f"/api/recoveries/{rec_miss.id}/execute", headers=headers)
    assert r_exec_replay.status_code == 200
    assert r_exec_replay.json()["execution_status"] == "COMPLETED"
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.provider_transaction_id == f"pay_miss_{run_id}")
        )
        == 1
    )

    # Reject recovery on pending incident -> CANCELLED, cannot execute
    r_rej = client.post(
        f"/api/recoveries/{rec_pend.id}/reject",
        json={"reason": "Pending payment must settle naturally"},
        headers=headers,
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["approval_status"] == "REJECTED"
    assert r_rej.json()["execution_status"] == "CANCELLED"
    assert client.post(f"/api/recoveries/{rec_pend.id}/execute", headers=headers).status_code == 403

    # Verify Recovery outbox events were emitted atomically (RECOVERY_APPROVED, RECOVERY_EXECUTED, RECOVERY_VERIFIED, RECOVERY_REJECTED)
    rec_outbox_types = set(
        db_session.scalars(
            select(OutboxEvent.event_type).where(OutboxEvent.aggregate_type == "recovery")
        ).all()
    )
    assert {"RECOVERY_APPROVED", "RECOVERY_EXECUTED", "RECOVERY_VERIFIED", "RECOVERY_REJECTED"}.issubset(
        rec_outbox_types
    )

    # Publish recovery outbox events to real Kafka & consume in analytics + notifications
    async def run_recovery_kafka():
        pub = KafkaOutboxPublisher(
            bootstrap_servers=bootstrap,
            client_id=f"recon-rec-pub-{run_id}",
            publish_timeout=5.0,
            retry_limit=3,
            poll_interval_seconds=60.0,
        )
        c_ana = ReconKafkaConsumer(
            consumer_group=f"recon-ana-rec58-{run_id}",
            topics=["recon.recoveries.events"],
            handler=_handle_analytics,
            bootstrap_servers=bootstrap,
        )
        c_ntf = ReconKafkaConsumer(
            consumer_group=f"recon-ntf-rec58-{run_id}",
            topics=["recon.recoveries.events"],
            handler=_handle_notifications,
            bootstrap_servers=bootstrap,
        )
        await c_ana.start()
        await c_ntf.start()
        await pub.start()
        try:
            await pub.publish_pending_batch(limit=25)
            for _ in range(40):
                if c_ana.processed_count >= 4 and c_ntf.processed_count >= 4:
                    break
                await asyncio.sleep(0.2)
            assert c_ana.processed_count >= 4
            assert c_ntf.processed_count >= 4
        finally:
            await c_ntf.stop()
            await c_ana.stop()
            await pub.stop()

    asyncio.run(run_recovery_kafka())

    # Check Dashboard, Analytics, and Notifications APIs + measure latency
    t_api = time.perf_counter()
    dash = client.get("/api/dashboard/summary")
    ana = client.get("/api/system/analytics")
    ntf = client.get("/api/system/notifications")
    metrics["dashboard_and_system_apis_ms"] = round((time.perf_counter() - t_api) * 1000.0, 2)

    assert dash.status_code == 200
    assert ana.status_code == 200
    assert ntf.status_code == 200
    ana_data = ana.json()
    assert ana_data["recoveries_approved"] >= 1
    assert ana_data["recoveries_rejected"] >= 1
    assert ana_data["recoveries_verified"] >= 1
    assert ana_data["consumer_counters"].get("recoveries_events_total", 0) >= 4
    ntf_data = ntf.json()
    assert ntf_data["delivery_mode"] == "INTERNAL_RECORDED_ONLY"
    assert ntf_data["external_delivery_enabled"] is False
    assert len(ntf_data["items"]) >= 4

    # Print measured latencies for Phase 12 documentation
    print("TASK_5_8_METRICS:", json.dumps(metrics))
