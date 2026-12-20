from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.order import Order
from backend.app.models.transaction import Transaction
from backend.app.services.reconciliation_engine import ReconciliationEngine


def test_indian_payment_methods_and_lifecycle(db_session: Session):
    now = utc_now()
    methods = [
        ("UPI", "SUCCEEDED", True),
        ("DEBIT_CARD", "SUCCEEDED", False),  # missing order
        ("CREDIT_CARD", "PENDING", False),  # pending payment
        ("NET_BANKING", "FAILED", False),   # failed payment
        ("WALLET", "SUCCEEDED", True),
        ("COD", "SUCCEEDED", True),
    ]
    for idx, (pm, status, create_order) in enumerate(methods, start=1):
        tid = f"txn_ind_pm_{idx}"
        pid = f"pay_ind_pm_{idx}"
        ref = f"ORD-IND-PM-{idx}"
        amt = Decimal("11543.59") + Decimal(idx * 100)
        txn = Transaction(
            id=tid,
            provider_transaction_id=pid,
            merchant_reference=ref,
            correlation_id=ref,
            amount=amt,
            currency="INR",
            payment_status=status,
            payment_method=pm,
            gateway_name="IndiPay-SIM",
            psp_bank="SuryaBank-SIM",
            created_at=now,
            updated_at=now,
        )
        db_session.add(txn)
        if create_order:
            db_session.add(
                Order(
                    id=f"ord_ind_pm_{idx}",
                    merchant_reference=ref,
                    provider_transaction_id=pid,
                    correlation_id=ref,
                    amount=amt,
                    currency="INR",
                    order_status="PAID" if pm != "COD" else "COD_CONFIRMED",
                    payment_mode="COD" if pm == "COD" else "PREPAID",
                    gst_amount=Decimal("1760.89"),
                    cgst_amount=Decimal("880.45"),
                    sgst_amount=Decimal("880.44"),
                    igst_amount=Decimal("0.00"),
                    shipping_state="Maharashtra",
                    shipping_pin="400001",
                    created_at=now,
                )
            )
    db_session.commit()

    engine = ReconciliationEngine(db_session)
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_1")).status == "RECONCILED"
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_2")).anomalies[0].incident_type == "MISSING_ORDER"
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_3")).anomalies[0].incident_type == "PENDING_PAYMENT"
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_4")).anomalies[0].incident_type == "UNKNOWN_STATE"
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_5")).status == "RECONCILED"
    assert engine.reconcile_transaction(db_session.get(Transaction, "txn_ind_pm_6")).status == "RECONCILED"


def test_9_step_indian_upi_end_to_end_acceptance(auth_client: TestClient, db_session: Session):
    # Step 1: Indian transaction enters the system
    ingest = auth_client.post(
        "/api/transactions",
        json={
            "provider_transaction_id": "pay_ind_upi_9001",
            "merchant_reference": "ORD-IND-UPI-9001",
            "amount": "11543.59",
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "idempotency_key": "idem_ind_upi_9001",
        },
    )
    assert ingest.status_code == 201
    txn_id = ingest.json()["id"]

    # Steps 2-6: Monitoring detects anomaly, creates incident, specialists investigate, RCA & recovery plan created
    detail = auth_client.get(f"/api/transactions/{txn_id}").json()
    assert detail["currency"] == "INR"
    assert detail["issue_type"] == "MISSING_ORDER"
    assert detail["rca"]["analysis_mode"] == "DETERMINISTIC_FALLBACK"
    assert len(detail["agent_trace"]) >= 4
    rec_id = detail["recoveries"][0]["id"]
    assert detail["recoveries"][0]["operation_type"] == "RECONSTRUCT_ORDER"
    assert detail["recoveries"][0]["approval_status"] == "PENDING"

    # Step 7: Human approval is obtained
    app_res = auth_client.post(f"/api/recoveries/{rec_id}/approve")
    assert app_res.status_code == 200
    assert app_res.json()["approval_status"] == "APPROVED"

    # Steps 8-9: Recovery executes idempotently & independent verification completes
    exec_res = auth_client.post(f"/api/recoveries/{rec_id}/execute").json()
    assert exec_res["execution_status"] == "COMPLETED"
    assert exec_res["verification_status"] == "VERIFIED"

    orders = db_session.scalars(
        select(Order).where(Order.merchant_reference == "ORD-IND-UPI-9001")
    ).all()
    assert len(orders) == 1
    assert orders[0].currency == "INR"
    assert Decimal(orders[0].amount) == Decimal("11543.59")
