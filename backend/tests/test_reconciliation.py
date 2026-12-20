from decimal import Decimal
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.order import Order
from backend.app.models.transaction import Transaction
from backend.app.services.reconciliation_engine import ReconciliationEngine


def test_successful_payment_with_existing_order(db_session: Session):
    now = utc_now()
    txn = Transaction(
        id="txn_ok",
        provider_transaction_id="ch_ok",
        merchant_reference="REF-OK",
        amount=Decimal("100.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    order = Order(
        id="ord_ok",
        merchant_reference="REF-OK",
        provider_transaction_id="ch_ok",
        amount=Decimal("100.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    db_session.add_all([txn, order])
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn)
    assert outcome.status == "RECONCILED"
    assert outcome.anomalies == []
    assert outcome.evidence["matching"]["amount_matches"] is True
    assert outcome.evidence["matching"]["currency_matches"] is True


def test_successful_payment_with_missing_order(db_session: Session):
    now = utc_now()
    txn = Transaction(
        id="txn_missing",
        provider_transaction_id="ch_missing",
        merchant_reference="REF-MISSING",
        amount=Decimal("250.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    db_session.add(txn)
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn)
    assert outcome.status == "DISCREPANCY"
    assert [a.incident_type for a in outcome.anomalies] == ["MISSING_ORDER"]


def test_pending_payment(db_session: Session):
    now = utc_now()
    txn = Transaction(
        id="txn_pending",
        provider_transaction_id="ch_pending",
        merchant_reference="REF-PENDING",
        amount=Decimal("75.00"),
        currency="EUR",
        payment_status="PENDING",
        created_at=now,
        updated_at=now,
    )
    db_session.add(txn)
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn)
    assert outcome.status == "DISCREPANCY"
    assert [a.incident_type for a in outcome.anomalies] == ["PENDING_PAYMENT"]


def test_duplicate_transaction(db_session: Session):
    now = utc_now()
    txn1 = Transaction(
        id="txn_dup_1",
        provider_transaction_id="ch_dup_1",
        merchant_reference="REF-DUP",
        amount=Decimal("50.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    txn2 = Transaction(
        id="txn_dup_2",
        provider_transaction_id="ch_dup_2",
        merchant_reference="REF-DUP",
        amount=Decimal("50.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    order = Order(
        id="ord_dup",
        merchant_reference="REF-DUP",
        provider_transaction_id="ch_dup_1",
        amount=Decimal("50.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    db_session.add_all([txn1, txn2, order])
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn1)
    assert outcome.status == "DISCREPANCY"
    assert "DUPLICATE_REFERENCE" in [a.incident_type for a in outcome.anomalies]


def test_amount_mismatch(db_session: Session):
    now = utc_now()
    txn = Transaction(
        id="txn_amt",
        provider_transaction_id="ch_amt",
        merchant_reference="REF-AMT",
        amount=Decimal("120.00"),
        currency="USD",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    order = Order(
        id="ord_amt",
        merchant_reference="REF-AMT",
        provider_transaction_id="ch_amt",
        amount=Decimal("100.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    db_session.add_all([txn, order])
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn)
    assert outcome.status == "DISCREPANCY"
    assert "AMOUNT_MISMATCH" in [a.incident_type for a in outcome.anomalies]


def test_currency_mismatch(db_session: Session):
    now = utc_now()
    txn = Transaction(
        id="txn_cur",
        provider_transaction_id="ch_cur",
        merchant_reference="REF-CUR",
        amount=Decimal("100.00"),
        currency="EUR",
        payment_status="SUCCEEDED",
        created_at=now,
        updated_at=now,
    )
    order = Order(
        id="ord_cur",
        merchant_reference="REF-CUR",
        provider_transaction_id="ch_cur",
        amount=Decimal("100.00"),
        currency="USD",
        order_status="PAID",
        created_at=now,
    )
    db_session.add_all([txn, order])
    db_session.commit()

    outcome = ReconciliationEngine(db_session).reconcile_transaction(txn)
    assert outcome.status == "DISCREPANCY"
    assert "CURRENCY_MISMATCH" in [a.incident_type for a in outcome.anomalies]
