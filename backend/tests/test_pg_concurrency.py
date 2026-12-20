from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import os
import threading
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.outbox_service import OutboxService
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def _pg_session_factory():
    url = os.getenv("RECON_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("PostgreSQL concurrency tests require RECON_TEST_DATABASE_URL=postgresql+psycopg://...")
    eng = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=10, future=True)
    return eng, sessionmaker(bind=eng, autoflush=False, autocommit=False, future=True)


def _seed_recovery(session, suffix: str) -> tuple[str, str, str]:
    now = utc_now()
    tid = f"txn_conc_{suffix}"
    iid = f"inc_conc_{suffix}"
    rid = f"rec_conc_{suffix}"
    session.add(
        Transaction(
            id=tid,
            provider_transaction_id=f"pay_conc_{suffix}",
            merchant_reference=f"ORD-CONC-{suffix}",
            amount=Decimal("11543.59"),
            currency="INR",
            payment_status="SUCCEEDED",
            created_at=now,
            updated_at=now,
        )
    )
    session.add(
        Incident(
            id=iid,
            transaction_id=tid,
            incident_type="MISSING_ORDER",
            severity="HIGH",
            status="AWAITING_APPROVAL",
            description="Missing order",
            evidence_json="{}",
            detected_at=now,
            updated_at=now,
        )
    )
    session.add(
        Recovery(
            id=rid,
            incident_id=iid,
            idempotency_key=f"idem_conc_{suffix}",
            proposed_action="Reconstruct missing order",
            operation_type="RECONSTRUCT_ORDER",
            approval_status="PENDING",
            execution_status="NOT_STARTED",
            verification_status="PENDING",
        )
    )
    session.commit()
    return tid, iid, rid


# Scenario 1 & 2: Two workers claim same event & concurrent batch claiming with SKIP LOCKED
def test_pg_concurrent_outbox_claiming_single_and_batch(db_session):
    eng, SessionFactory = _pg_session_factory()
    try:
        with SessionFactory() as setup_db:
            OutboxService(setup_db).ingest_transaction(
                txn_id="txn_pg_c1",
                provider_transaction_id="pay_pg_c1",
                merchant_reference="ORD-PG-C1",
                amount=Decimal("11543.59"),
                currency="INR",
                payment_status="SUCCEEDED",
            )

        barrier = threading.Barrier(2)

        def worker_claim(wid: str):
            with SessionFactory() as db:
                barrier.wait(timeout=5.0)
                claimed = OutboxService(db).claim_pending_events(worker_id=wid, limit=5)
                return [e.id for e in claimed]

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(worker_claim, "worker-A")
            f2 = pool.submit(worker_claim, "worker-B")
            r1, r2 = f1.result(timeout=10.0), f2.result(timeout=10.0)

        assert len(r1) + len(r2) == 1

        with SessionFactory() as setup_db:
            for i in range(10):
                OutboxService(setup_db).ingest_transaction(
                    txn_id=f"txn_pg_b_{i}",
                    provider_transaction_id=f"pay_pg_b_{i}",
                    merchant_reference=f"ORD-PG-B-{i}",
                    amount=Decimal("11543.59"),
                    currency="INR",
                    payment_status="SUCCEEDED",
                )

        barrier2 = threading.Barrier(2)

        def worker_batch(wid: str):
            with SessionFactory() as db:
                barrier2.wait(timeout=5.0)
                return [e.id for e in OutboxService(db).claim_pending_events(worker_id=wid, limit=5)]

        with ThreadPoolExecutor(max_workers=2) as pool:
            b1 = pool.submit(worker_batch, "batch-worker-1")
            b2 = pool.submit(worker_batch, "batch-worker-2")
            ids1, ids2 = b1.result(timeout=10.0), b2.result(timeout=10.0)

        assert len(ids1) == 5 and len(ids2) == 5
        assert set(ids1).isdisjoint(set(ids2))
    finally:
        eng.dispose()


# Scenario 3: Worker crashes after claiming; lease expiry permits reclamation
def test_pg_expired_outbox_lease_reclamation(db_session):
    eng, SessionFactory = _pg_session_factory()
    try:
        with SessionFactory() as db:
            _, evt, _ = OutboxService(db).ingest_transaction(
                txn_id="txn_pg_lease",
                provider_transaction_id="pay_pg_lease",
                merchant_reference="ORD-PG-LEASE",
                amount=Decimal("11543.59"),
                currency="INR",
                payment_status="SUCCEEDED",
            )
            evt.status = "CLAIMED"
            evt.claimed_by = "crashed-worker"
            evt.claimed_at = utc_now() - timedelta(seconds=120)
            db.commit()

        with SessionFactory() as db2:
            reclaimed = OutboxService(db2).claim_pending_events(
                worker_id="recovery-worker", stale_seconds=60
            )
            assert len(reclaimed) == 1
            assert reclaimed[0].claimed_by == "recovery-worker"
    finally:
        eng.dispose()


# Scenario 4 & 5: Simultaneous approvals and approve/reject race
def test_pg_concurrent_approvals_and_approve_reject_race(db_session):
    eng, SessionFactory = _pg_session_factory()
    try:
        with SessionFactory() as db:
            _, _, rid_app = _seed_recovery(db, "app")
            _, _, rid_race = _seed_recovery(db, "race")

        # 4. Two operators approve simultaneously
        barrier = threading.Barrier(2)

        def do_approve(op: str):
            with SessionFactory() as db:
                barrier.wait(timeout=5.0)
                try:
                    RecoveryExecutor(db).approve(rid_app, approver_identity=op)
                    return "OK"
                except RecoveryError as err:
                    return f"ERR:{err.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_approve, "op1@recon.in")
            f2 = pool.submit(do_approve, "op2@recon.in")
            res = [f1.result(timeout=10.0), f2.result(timeout=10.0)]
        assert sorted(res) == ["ERR:409", "OK"]

        # 5. Approve vs Reject race
        barrier_race = threading.Barrier(2)

        def racer(action: str):
            with SessionFactory() as db:
                barrier_race.wait(timeout=5.0)
                try:
                    if action == "approve":
                        RecoveryExecutor(db).approve(rid_race, approver_identity="op1@recon.in")
                    else:
                        RecoveryExecutor(db).reject(rid_race, approver_identity="op2@recon.in", reason="Hold")
                    return f"{action}:OK"
                except RecoveryError as err:
                    return f"{action}:ERR:{err.status_code}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_app = pool.submit(racer, "approve")
            f_rej = pool.submit(racer, "reject")
            outcomes = [f_app.result(timeout=10.0), f_rej.result(timeout=10.0)]

        ok_count = sum(1 for o in outcomes if o.endswith(":OK"))
        err_count = sum(1 for o in outcomes if ":ERR:409" in o)
        assert ok_count == 1 and err_count == 1
    finally:
        eng.dispose()


# Scenario 6, 7, 8, 9, 10: Concurrent execution, failure rollback & retry, repeated exec, independent parallel recoveries
def test_pg_concurrent_execution_rollback_retry_and_parallelism(db_session):
    eng, SessionFactory = _pg_session_factory()
    try:
        with SessionFactory() as db:
            tid1, _, rid1 = _seed_recovery(db, "ex1")
            tid2, _, rid2 = _seed_recovery(db, "ex2")
            tid_fail, _, rid_fail = _seed_recovery(db, "fail")
            RecoveryExecutor(db).approve(rid1, "op@recon.in")
            RecoveryExecutor(db).approve(rid2, "op@recon.in")
            RecoveryExecutor(db).approve(rid_fail, "op@recon.in")

        # 6. Two simultaneous execution requests on same recovery -> 1 order, 1 kafka event
        barrier = threading.Barrier(2)

        def do_exec(rid: str):
            with SessionFactory() as db:
                barrier.wait(timeout=5.0)
                res = RecoveryExecutor(db).execute(rid, actor="op@recon.in")
                return res.execution_status, res.verification_status

        with ThreadPoolExecutor(max_workers=2) as pool:
            e1 = pool.submit(do_exec, rid1)
            e2 = pool.submit(do_exec, rid1)
            assert e1.result(timeout=10.0) == ("COMPLETED", "VERIFIED")
            assert e2.result(timeout=10.0) == ("COMPLETED", "VERIFIED")

        with SessionFactory() as check_db:
            assert check_db.scalar(select(func.count()).select_from(Order).where(Order.merchant_reference == "ORD-CONC-ex1")) == 1
            assert check_db.scalar(select(func.count()).select_from(KafkaEvent).where(KafkaEvent.transaction_id == tid1)) == 1

        # 8. Repeated request after completion -> still 1 order
        with SessionFactory() as db:
            RecoveryExecutor(db).execute(rid1, actor="op@recon.in")
            assert db.scalar(select(func.count()).select_from(Order).where(Order.merchant_reference == "ORD-CONC-ex1")) == 1

        # 9. Injected mid-execution failure rolls back partial Order/Kafka mutations cleanly
        with SessionFactory() as db:
            ex = RecoveryExecutor(db)
            with patch.object(ex, "_apply_mutation", side_effect=RuntimeError("Simulated DB failure")):
                with pytest.raises(RecoveryError) as err:
                    ex.execute(rid_fail, actor="op@recon.in")
                assert err.value.status_code == 500

        with SessionFactory() as check_db:
            rec_f = check_db.get(Recovery, rid_fail)
            assert rec_f.execution_status == "FAILED"
            assert check_db.scalar(select(func.count()).select_from(Order).where(Order.merchant_reference == "ORD-CONC-fail")) == 0

        # 7. Retry after failure succeeds cleanly
        with SessionFactory() as db:
            retried = RecoveryExecutor(db).execute(rid_fail, actor="op@recon.in")
            assert retried.execution_status == "COMPLETED"
            assert retried.verification_status == "VERIFIED"

        # 10. Two different recoveries execute concurrently without blocking each other
        with SessionFactory() as db:
            _, _, rid_p1 = _seed_recovery(db, "p1")
            _, _, rid_p2 = _seed_recovery(db, "p2")
            RecoveryExecutor(db).approve(rid_p1, "op@recon.in")
            RecoveryExecutor(db).approve(rid_p2, "op@recon.in")

        barrier_p = threading.Barrier(2)

        def exec_parallel(rid: str):
            with SessionFactory() as db:
                barrier_p.wait(timeout=5.0)
                res = RecoveryExecutor(db).execute(rid, actor="op@recon.in")
                return res.execution_status, res.verification_status

        with ThreadPoolExecutor(max_workers=2) as pool:
            p1 = pool.submit(exec_parallel, rid_p1)
            p2 = pool.submit(exec_parallel, rid_p2)
            assert p1.result(timeout=10.0) == ("COMPLETED", "VERIFIED")
            assert p2.result(timeout=10.0) == ("COMPLETED", "VERIFIED")
    finally:
        eng.dispose()
