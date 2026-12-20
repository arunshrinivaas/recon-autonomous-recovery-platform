import json
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.indian_commerce import (
    InventoryItem,
    InventoryReservation,
    OrderItem,
    RefundRecord,
    ScenarioGroundTruth,
    ServiceMetric,
    ShipmentRecord,
    SyntheticCustomer,
    SyntheticMerchant,
)
from backend.app.models.order import Order
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.outbox_service import OutboxService
from backend.app.synthetic.constants import (
    CARRIERS,
    GATEWAYS,
    INDIAN_LOCATIONS,
    MERCHANT_TEMPLATES,
    PAYMENT_METHODS,
    PROFILES,
    PSP_BANKS,
)
from backend.app.synthetic.scenarios import SCENARIO_CATALOG, inject_scenario


@dataclass
class GenerationJobState:
    job_id: str
    profile: str
    seed: int
    total_target: int
    inserted: int = 0
    scenarios_injected: int = 0
    incidents_created: int = 0
    status: str = "RUNNING"  # RUNNING | COMPLETED | FAILED
    started_at: float = field(default_factory=time.perf_counter)
    elapsed_seconds: float = 0.0
    throughput_tps: float = 0.0
    error: str | None = None


ACTIVE_JOBS: dict[str, GenerationJobState] = {}
CURRENT_SYNTHETIC_PROFILE: dict[str, str | int | None] = {
    "profile": None,
    "seed": None,
    "scenarios_injected": 0,
}


def reset_synthetic_database(db: Session) -> None:
    """Explicitly clear all operational and synthetic tables."""
    for model in (
        AuditLog,
        Recovery,
        Incident,
        OutboxEvent,
        ApplicationLog,
        KafkaEvent,
        DeploymentRecord,
        ScenarioGroundTruth,
        ServiceMetric,
        ShipmentRecord,
        RefundRecord,
        InventoryReservation,
        OrderItem,
        InventoryItem,
        Order,
        Transaction,
        SyntheticCustomer,
        SyntheticMerchant,
    ):
        db.execute(delete(model))
    db.commit()
    CURRENT_SYNTHETIC_PROFILE.update({"profile": None, "seed": None, "scenarios_injected": 0})


class SyntheticDataEngine:
    """Deterministic, chunked Indian e-commerce synthetic data generator."""

    def __init__(self, db: Session, seed: int = 20261218, chunk_size: int = 5000):
        self.db = db
        self.seed = seed
        self.rng = random.Random(seed)
        self.chunk_size = chunk_size

    def _pick_payment_method(self) -> str:
        methods, weights = zip(*PAYMENT_METHODS)
        return self.rng.choices(methods, weights=weights, k=1)[0]

    def generate(
        self,
        profile: str = "DEVELOPMENT",
        total_transactions: int | None = None,
        scenario_count: int | None = None,
        job_state: GenerationJobState | None = None,
        dispatch_investigations: bool = True,
    ) -> dict:
        profile_upper = profile.upper()
        cfg = PROFILES.get(profile_upper, PROFILES["DEVELOPMENT"])
        target = total_transactions if total_transactions is not None else cfg["transactions"]
        num_scenarios = scenario_count if scenario_count is not None else cfg["scenarios"]
        num_scenarios = min(num_scenarios, target)

        start = time.perf_counter()
        reset_synthetic_database(self.db)

        base_time = datetime(2026, 12, 18, 4, 0, 0, tzinfo=timezone.utc)

        # 1. Seed synthetic customers (up to 1000 reusable identities) & merchants
        num_customers = min(1000, max(50, target // 10))
        customers = []
        for idx in range(num_customers):
            city, state, pin = INDIAN_LOCATIONS[idx % len(INDIAN_LOCATIONS)]
            customers.append(
                {
                    "id": f"cust_ind_{idx:04d}",
                    "customer_code": f"CUST-IND-{idx:05d}",
                    "city": city,
                    "state": state,
                    "pin_code": pin,
                    "is_synthetic": True,
                    "data_origin": "SYNTHETIC",
                    "created_at": base_time,
                }
            )
        self.db.execute(insert(SyntheticCustomer), customers)

        merchants = []
        inventory_items = []
        for m_idx, (code, name, gstin, cat, state, pin, _) in enumerate(MERCHANT_TEMPLATES):
            mid = f"mrc_ind_{m_idx:02d}"
            merchants.append(
                {
                    "id": mid,
                    "merchant_code": code,
                    "business_name": name,
                    "gstin_synthetic": gstin,
                    "category": cat,
                    "state": state,
                    "pin_code": pin,
                    "is_synthetic": True,
                    "data_origin": "SYNTHETIC",
                    "created_at": base_time,
                }
            )
            inventory_items.append(
                {
                    "id": f"inv_{m_idx:02d}",
                    "sku": f"SKU-IND-{m_idx + 1:03d}",
                    "merchant_id": mid,
                    "product_category": cat,
                    "available_qty": 50000,
                    "reserved_qty": 0,
                    "is_synthetic": True,
                    "updated_at": base_time,
                }
            )
        self.db.execute(insert(SyntheticMerchant), merchants)
        self.db.execute(insert(InventoryItem), inventory_items)
        self.db.commit()

        # 2. Stream transactions + correlated orders/items/shipments/outbox in bounded chunks
        scenario_start_idx = max(1, target - num_scenarios + 1)
        inserted = 0

        while inserted < target:
            batch_end = min(target, inserted + self.chunk_size)
            txn_rows = []
            ord_rows = []
            item_rows = []
            ship_rows = []
            outbox_rows = []

            for i in range(inserted + 1, batch_end + 1):
                tid = f"txn_ind_{i:07d}"
                oid = f"ord_ind_{i:07d}"
                pid = f"pay_ind_{self.seed}_{i:07d}"
                ref = f"ORD-IND-{i:07d}"
                corr_id = f"CORR-IND-{self.seed}-{i:07d}"
                idem = f"idem_ind_{self.seed}_{i:07d}"

                cust = customers[(i - 1) % num_customers]
                m_idx = (i - 1) % len(MERCHANT_TEMPLATES)
                _, _, _, cat, m_state, _, gst_rate = MERCHANT_TEMPLATES[m_idx]

                base_price = Decimal(self.rng.randint(250, 12500))
                gst_amt = (base_price * gst_rate / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                total_amt = base_price + gst_amt
                intra_state = cust["state"] == m_state
                cgst = (gst_amt / Decimal("2")).quantize(Decimal("0.01")) if intra_state else Decimal("0.00")
                sgst = gst_amt - cgst if intra_state else Decimal("0.00")
                igst = Decimal("0.00") if intra_state else gst_amt

                pm = self._pick_payment_method()
                gw = GATEWAYS[i % len(GATEWAYS)]
                psp = PSP_BANKS[i % len(PSP_BANKS)]
                ts = base_time + timedelta(seconds=i)
                is_scenario = i >= scenario_start_idx

                txn_rows.append(
                    {
                        "id": tid,
                        "provider_transaction_id": pid,
                        "merchant_reference": ref,
                        "idempotency_key": idem,
                        "correlation_id": corr_id,
                        "customer_id": cust["id"],
                        "merchant_id": f"mrc_ind_{m_idx:02d}",
                        "amount": total_amt,
                        "currency": "INR",
                        "payment_status": "SUCCEEDED",
                        "payment_method": pm,
                        "gateway_name": gw,
                        "psp_bank": psp,
                        "attempt_number": 1,
                        "response_time_ms": self.rng.randint(45, 290),
                        "is_synthetic": True,
                        "data_origin": "SYNTHETIC",
                        "created_at": ts,
                        "updated_at": ts,
                    }
                )
                ord_rows.append(
                    {
                        "id": oid,
                        "merchant_reference": ref,
                        "provider_transaction_id": pid,
                        "idempotency_key": idem,
                        "correlation_id": corr_id,
                        "customer_id": cust["id"],
                        "merchant_id": f"mrc_ind_{m_idx:02d}",
                        "amount": total_amt,
                        "currency": "INR",
                        "order_status": "PAID" if pm != "COD" else "COD_CONFIRMED",
                        "payment_mode": "COD" if pm == "COD" else "PREPAID",
                        "gst_amount": gst_amt,
                        "cgst_amount": cgst,
                        "sgst_amount": sgst,
                        "igst_amount": igst,
                        "shipping_state": cust["state"],
                        "shipping_pin": cust["pin_code"],
                        "is_synthetic": True,
                        "data_origin": "SYNTHETIC",
                        "created_at": ts + timedelta(seconds=1),
                    }
                )
                item_rows.append(
                    {
                        "id": f"itm_ind_{i:07d}",
                        "order_id": oid,
                        "sku": f"SKU-IND-{m_idx + 1:03d}",
                        "product_category": cat,
                        "quantity": 1,
                        "unit_price": base_price,
                        "gst_rate": gst_rate,
                        "gst_amount": gst_amt,
                        "is_synthetic": True,
                    }
                )
                ship_rows.append(
                    {
                        "id": f"shp_ind_{i:07d}",
                        "order_id": oid,
                        "correlation_id": corr_id,
                        "carrier": CARRIERS[i % len(CARRIERS)],
                        "awb_synthetic": f"AWB-SYN-{self.seed}-{i:07d}",
                        "shipment_status": "DISPATCHED" if not is_scenario else "PENDING",
                        "destination_city": cust["city"],
                        "destination_state": cust["state"],
                        "destination_pin": cust["pin_code"],
                        "is_synthetic": True,
                        "updated_at": ts + timedelta(minutes=30),
                    }
                )
                outbox_rows.append(
                    {
                        "id": f"out_ind_{i:07d}",
                        "event_type": "TRANSACTION_INGESTED",
                        "aggregate_type": "transaction",
                        "aggregate_id": tid,
                        "dedup_key": f"txn_ingest:{pid}",
                        "payload_json": json.dumps({"transaction_id": tid}),
                        # Normal baseline records are deterministically reconciled;
                        # Scenario records enter as PENDING for outbox + ADK investigation.
                        "status": "PENDING" if is_scenario else "PROCESSED",
                        "retry_count": 0,
                        "created_at": ts,
                        "processed_at": None if is_scenario else ts,
                    }
                )

            self.db.execute(insert(Transaction), txn_rows)
            self.db.execute(insert(Order), ord_rows)
            self.db.execute(insert(OrderItem), item_rows)
            self.db.execute(insert(ShipmentRecord), ship_rows)
            self.db.execute(insert(OutboxEvent), outbox_rows)
            self.db.commit()

            inserted = batch_end
            if job_state:
                elapsed = max(0.001, time.perf_counter() - start)
                job_state.inserted = inserted
                job_state.elapsed_seconds = round(elapsed, 3)
                job_state.throughput_tps = round(inserted / elapsed, 1)

        # 3. Inject controlled failure scenarios on the tail transactions
        injected = 0
        for idx, i in enumerate(range(scenario_start_idx, target + 1)):
            tid = f"txn_ind_{i:07d}"
            oid = f"ord_ind_{i:07d}"
            txn = self.db.get(Transaction, tid)
            order = self.db.get(Order, oid)
            if txn:
                scen_def = SCENARIO_CATALOG[idx % len(SCENARIO_CATALOG)]
                inject_scenario(
                    self.db,
                    scenario_index=idx + 1,
                    scenario_def=scen_def,
                    txn=txn,
                    order=order,
                    trigger_time=txn.created_at,
                )
                injected += 1
        self.db.commit()

        # 4. Run Outbox deterministic detection + ADK investigation ONLY for pending scenario events
        incidents_created = 0
        if dispatch_investigations:
            outbox_svc = OutboxService(self.db)
            processed = outbox_svc.process_pending_batch(
                worker_id="synthetic-scenario-worker",
                limit=max(50, num_scenarios + 10),
                orchestrator=orchestrator,
            )
            _ = processed
            incidents_created = len(
                self.db.scalars(select(Incident.id)).all()
            )

        elapsed_total = max(0.001, time.perf_counter() - start)
        CURRENT_SYNTHETIC_PROFILE.update(
            {
                "profile": profile_upper,
                "seed": self.seed,
                "scenarios_injected": injected,
            }
        )
        if job_state:
            job_state.scenarios_injected = injected
            job_state.incidents_created = incidents_created
            job_state.elapsed_seconds = round(elapsed_total, 3)
            job_state.throughput_tps = round(target / elapsed_total, 1)
            job_state.status = "COMPLETED"

        return {
            "profile": profile_upper,
            "seed": self.seed,
            "transactions_generated": target,
            "scenarios_injected": injected,
            "incidents_created": incidents_created,
            "elapsed_seconds": round(elapsed_total, 3),
            "throughput_tps": round(target / elapsed_total, 1),
            "data_origin": "SYNTHETIC",
        }
