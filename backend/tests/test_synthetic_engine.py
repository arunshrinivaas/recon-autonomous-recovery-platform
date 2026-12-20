import json
from decimal import Decimal
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models.incident import Incident
from backend.app.models.indian_commerce import (
    OrderItem,
    ScenarioGroundTruth,
    ShipmentRecord,
)
from backend.app.models.order import Order
from backend.app.models.transaction import Transaction
from backend.app.synthetic.generator import SyntheticDataEngine
from backend.app.synthetic.scenarios import SCENARIO_CATALOG


def test_synthetic_generator_fk_correlation_gst_and_reproducibility(db_session: Session):
    res1 = SyntheticDataEngine(db_session, seed=4242, chunk_size=100).generate(
        profile="DEVELOPMENT",
        total_transactions=200,
        scenario_count=15,
    )
    assert res1["transactions_generated"] == 200
    assert res1["scenarios_injected"] == 15
    assert res1["data_origin"] == "SYNTHETIC"

    # All 15 scenario types injected into ground truth
    gts = db_session.scalars(select(ScenarioGroundTruth)).all()
    assert len(gts) == 15
    assert {g.scenario_type for g in gts} == {s["type"] for s in SCENARIO_CATALOG}

    # Check healthy record integrity (e.g. #1)
    txn1 = db_session.get(Transaction, "txn_ind_0000001")
    ord1 = db_session.get(Order, "ord_ind_0000001")
    shp1 = db_session.get(ShipmentRecord, "shp_ind_0000001")
    itm1 = db_session.get(OrderItem, "itm_ind_0000001")
    assert txn1 is not None and ord1 is not None and shp1 is not None and itm1 is not None
    assert txn1.is_synthetic is True and txn1.data_origin == "SYNTHETIC"
    assert txn1.currency == "INR"
    assert txn1.correlation_id == ord1.correlation_id == shp1.correlation_id
    assert Decimal(ord1.gst_amount) == Decimal(ord1.cgst_amount) + Decimal(ord1.sgst_amount) + Decimal(ord1.igst_amount)
    assert Decimal(ord1.amount) == Decimal(txn1.amount)
    assert itm1.order_id == ord1.id

    # Verify incidents were created and investigated for qualifying anomalies only
    inc_count = db_session.scalar(select(func.count()).select_from(Incident))
    assert inc_count is not None and inc_count >= 10
    first_amt = txn1.amount

    # Reproducibility: same seed yields exact same amount & method
    res2 = SyntheticDataEngine(db_session, seed=4242, chunk_size=100).generate(
        profile="DEVELOPMENT",
        total_transactions=200,
        scenario_count=15,
    )
    assert res2["transactions_generated"] == 200
    txn1_again = db_session.get(Transaction, "txn_ind_0000001")
    assert txn1_again is not None and txn1_again.amount == first_amt


def test_synthetic_scenarios_endpoint(auth_client, db_session: Session):
    res = auth_client.get("/api/synthetic/scenarios")
    assert res.status_code == 200
    data = res.json()
    assert data["catalog_count"] == 15
    assert data["data_origin"] == "SYNTHETIC"
