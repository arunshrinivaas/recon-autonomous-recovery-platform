from datetime import timedelta
from decimal import Decimal
import pytest
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.indian_commerce import RefundRecord
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.seed.demo_data import run_reproducible_demo_scenario, seed_demo_data
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor


def test_demo_seeds_are_inr_first(db_session: Session):
    seed_demo_data(db_session)
    t1 = db_session.get(Transaction, "txn_1001")
    assert t1 is not None
    assert t1.currency == "INR"
    assert Decimal(t1.amount) == Decimal("22625.43")

    run_reproducible_demo_scenario(db_session, total_transactions=50)
    t_sim = db_session.get(Transaction, "txn_sim_0001")
    assert t_sim is not None
    assert t_sim.currency == "INR"
    assert Decimal(t_sim.amount) == Decimal("11643.59")


def test_currency_mismatch_and_refund_cap_block_recovery(db_session: Session):
    now = utc_now()
    # 1. Currency mismatch blocks RECONSTRUCT_ORDER / RETRY_DOWNSTREAM
    txn = Transaction(
        id="txn_cur_blk",
        provider_transaction_id="pay_cur_blk",
        merchant_reference="TXN-CUR-BLK",
        amount=Decimal("11543.59"),
        currency="INR",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    order = Order(
        id="ord_cur_blk",
        merchant_reference="TXN-CUR-BLK",
        provider_transaction_id="pay_cur_blk",
        amount=Decimal("125.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    inc = Incident(
        id="inc_cur_blk",
        transaction_id="txn_cur_blk",
        incident_type="CURRENCY_MISMATCH",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Currency mismatch",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    rec = Recovery(
        id="rec_cur_blk",
        incident_id="inc_cur_blk",
        idempotency_key="idem_cur_blk",
        proposed_action="Retry",
        operation_type="RETRY_DOWNSTREAM",
        approval_status="APPROVED",
        approver_identity="op@recon.local",
        approved_at=now,
        approval_expires_at=now + timedelta(minutes=30),
    )
    db_session.add_all([txn, order, inc, rec])
    db_session.commit()

    executor = RecoveryExecutor(db_session)
    with pytest.raises(RecoveryError) as exc:
        executor.execute(rec, actor="op@recon.local")
    assert exc.value.status_code == 409

    # 2. Refund cannot exceed captured amount
    txn2 = Transaction(
        id="txn_ref_cap",
        provider_transaction_id="pay_ref_cap",
        merchant_reference="TXN-REF-CAP",
        amount=Decimal("1000.00"),
        currency="INR",
        payment_status="FAILED",
        created_at=now,
        updated_at=now,
    )
    refund2 = RefundRecord(
        id="ref_cap_1",
        transaction_id="txn_ref_cap",
        order_id=None,
        correlation_id="TXN-REF-CAP",
        refund_amount=Decimal("1500.00"),
        currency="INR",
        reason="Excess refund test",
        status="FAILED",
        is_synthetic=True,
    )
    inc2 = Incident(
        id="inc_ref_cap",
        transaction_id="txn_ref_cap",
        incident_type="UNKNOWN_STATE",
        severity="HIGH",
        status="AWAITING_APPROVAL",
        description="Excess refund",
        evidence_json="{}",
        detected_at=now,
        updated_at=now,
    )
    rec2 = Recovery(
        id="rec_ref_cap",
        incident_id="inc_ref_cap",
        idempotency_key="idem_ref_cap",
        proposed_action="Retry refund",
        operation_type="RETRY_REFUND",
        approval_status="APPROVED",
        approver_identity="op@recon.local",
        approved_at=now,
        approval_expires_at=now + timedelta(minutes=30),
    )
    db_session.add_all([txn2, refund2, inc2, rec2])
    db_session.commit()

    with pytest.raises(RecoveryError) as exc2:
        executor.execute(rec2, actor="op@recon.local")
    assert exc2.value.status_code == 409
