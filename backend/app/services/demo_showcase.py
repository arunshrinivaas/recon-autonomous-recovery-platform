"""Controlled, isolated 8-scenario Demo Showcase Pack for RECON operator decision demonstrations."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.auren_correlation import AurenCorrelationState
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.evidence_freshness import compute_evidence_version

SHOWCASE_DATA_ORIGIN = "DEMO_SHOWCASE"
SHOWCASE_CORR_PREFIX = "showcase-"


def derive_decision_recommendation(
    *,
    incident_type: str,
    payment_status: str,
    order_status: str,
    operation_type: str,
    is_stale: bool = False,
    currency_mismatch: bool = False,
    duplicate_unconfirmed: bool = False,
    missing_evidence: list[str] | None = None,
) -> dict:
    """Derive an evidence-backed operator decision recommendation (APPROVE | REJECT | WAIT | ESCALATE)."""
    itype = (incident_type or "").upper()
    pstat = (payment_status or "").upper()
    ostat = (order_status or "").upper()
    op = (operation_type or "").upper()
    missing = list(missing_evidence or [])

    if is_stale:
        return {
            "recommended_decision": "REJECT",
            "explanation": (
                "Underlying evidence changed after the initial diagnosis (for example, order or payment state "
                "updated). Reject this stale recovery plan and refresh investigation before authorizing any action."
            ),
            "preconditions": [
                "Re-investigate incident to recompute canonical evidence_version.",
                "Verify current order and payment state before proposing a new action.",
            ],
            "risks_of_proceeding": [
                "Executing a stale plan could duplicate an already-created order or act on outdated payment facts.",
            ],
            "missing_evidence": missing or ["Fresh investigation snapshot matching current DB/event state"],
        }

    if currency_mismatch or itype in ("AMOUNT_MISMATCH", "CURRENCY_MISMATCH"):
        return {
            "recommended_decision": "REJECT",
            "explanation": (
                "Captured payment amount or currency does not match the commerce order record. "
                "Automated recovery must be rejected/blocked until finance reconciles the discrepancy."
            ),
            "preconditions": [
                "Payment currency and order currency must match (INR).",
                "Finance/operations must confirm settlement amount before any adjustment.",
            ],
            "risks_of_proceeding": [
                "Automated financial adjustment or refund could over-refund or corrupt ledger balances.",
            ],
            "missing_evidence": missing or ["FX/pricing reconciliation confirmation from finance"],
        }

    if pstat == "PENDING" and itype in ("PENDING_PAYMENT_UNCERTAIN", "PENDING_PAYMENT", "UNKNOWN_STATE"):
        return {
            "recommended_decision": "WAIT",
            "explanation": (
                "Payment gateway state is still PENDING within the settlement window. "
                "Wait for final gateway confirmation rather than reconstructing an order or issuing a refund."
            ),
            "preconditions": [
                "Gateway settlement callback or status poll must reach SUCCEEDED or FAILED.",
            ],
            "risks_of_proceeding": [
                "Reconstructing an order before payment settles risks uncollected fulfilment.",
                "Refunding a pending payment can cause gateway state corruption.",
            ],
            "missing_evidence": missing or ["Final PSP settlement confirmation (SUCCEEDED/FAILED)"],
        }

    if itype == "DUPLICATE_PAYMENT" or duplicate_unconfirmed:
        return {
            "recommended_decision": "ESCALATE",
            "explanation": (
                "Potential duplicate payment reference detected across gateway attempts, but a second settled "
                "capture is not yet confirmed. Escalate to PSP reconciliation before approving any refund."
            ),
            "preconditions": [
                "Confirm two distinct settled captures in PSP settlement report.",
                "Verify customer was actually debited twice before any refund.",
            ],
            "risks_of_proceeding": [
                "Issuing a refund when only one capture settled causes revenue loss.",
            ],
            "missing_evidence": missing or ["PSP settlement batch proof of dual capture"],
        }

    if itype == "SHIPMENT_CREATION_FAILED" or op == "RETRY_SHIPMENT_DISPATCH":
        return {
            "recommended_decision": "ESCALATE",
            "explanation": (
                "Payment and order are both confirmed, but downstream carrier/shipment creation failed. "
                "Escalate to fulfilment operations to verify warehouse manifest before re-dispatching."
            ),
            "preconditions": [
                "Confirm order is in CONFIRMED state and inventory is allocated.",
                "Verify carrier API availability to avoid duplicate AWB generation.",
            ],
            "risks_of_proceeding": [
                "Blind retry during carrier outage may create duplicate airway bills.",
            ],
            "missing_evidence": missing or ["Carrier dispatch acknowledgement / AWB"],
        }

    if itype in ("MISSING_ORDER", "ORDER_CREATION_FAILED") and pstat == "SUCCEEDED" and ostat in ("MISSING", "UNKNOWN", "CREATION_FAILED"):
        if missing:
            return {
                "recommended_decision": "REJECT",
                "explanation": (
                    "Payment succeeded without an order, but required order item context is missing. "
                    "Do not reconstruct with guessed items."
                ),
                "preconditions": ["Original order line items (variant_id, quantity) must be present."],
                "risks_of_proceeding": ["Reconstructing an order without verified items corrupts inventory and fulfilment."],
                "missing_evidence": missing,
            }
        return {
            "recommended_decision": "APPROVE",
            "explanation": (
                "Payment capture is confirmed (SUCCEEDED) with valid INR amount and preserved line-item context, "
                "while no order record exists. Approving order reconstruction resolves the customer-facing gap safely."
            ),
            "preconditions": [
                "Payment status is SUCCEEDED and currency is INR.",
                "No existing order for merchant_reference.",
                "Original item context is present and evidence is fresh.",
            ],
            "risks_of_proceeding": [
                "Low risk: idempotency key and AUREN internal API prevent duplicate order creation.",
            ],
            "missing_evidence": [],
        }

    if itype == "INVENTORY_CONFLICT":
        return {
            "recommended_decision": "APPROVE",
            "explanation": (
                "Stale inventory reservation hold is blocking stock without a completed order. "
                "Approving reservation release safely restores available inventory."
            ),
            "preconditions": [
                "Confirm no CONFIRMED order depends on this reservation.",
                "Verify reservation reference exists in AUREN inventory service.",
            ],
            "risks_of_proceeding": [
                "Minimal risk when no confirmed order is linked.",
            ],
            "missing_evidence": [],
        }

    if itype in ("FAILED_PAYMENT",) or (pstat == "FAILED" and ostat in ("MISSING", "UNKNOWN")):
        return {
            "recommended_decision": "APPROVE",
            "explanation": (
                "Payment is definitively FAILED with no funds captured and no order created. "
                "Approving notification/closure cleanly resolves the incident with zero financial impact."
            ),
            "preconditions": [
                "Confirm payment_status == FAILED and zero captured amount.",
            ],
            "risks_of_proceeding": [
                "No financial mutation; notification/closure only.",
            ],
            "missing_evidence": [],
        }

    return {
        "recommended_decision": "ESCALATE",
        "explanation": "Requires operator review of correlated payment, order, and gateway evidence.",
        "preconditions": ["Verify payment and order records before execution."],
        "risks_of_proceeding": ["Unverified state transition could cause operational discrepancy."],
        "missing_evidence": missing,
    }


def _showcase_definitions() -> list[dict]:
    now = utc_now()
    return [
        {
            "key": "sc_01",
            "txn_id": "txn_sc_01_missing_order",
            "prov_txn_id": "pay_sc_01_missing_order",
            "mref": "AUR-SC-01",
            "corr_id": "showcase-sc01-missing-order",
            "amount": Decimal("4500.00"),
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "payment_method": "UPI",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "HDFC-UPI",
            "attempt_number": 1,
            "order": None,
            "incident_id": "inc_sc_01_missing_order",
            "incident_type": "MISSING_ORDER",
            "severity": "HIGH",
            "description": "Payment ₹4,500.00 (UPI) succeeded, but AUREN order creation failed and no order record exists.",
            "recovery_id": "rec_sc_01_missing_order",
            "operation_type": "RECONSTRUCT_ORDER",
            "target": "auren_commerce_api",
            "proposed_action": "Reconstruct missing AUREN order AUR-SC-01 via authenticated internal API",
            "risk": "MEDIUM",
            "reason": "Confirmed UPI capture with preserved line-item context and missing order record.",
            "expected_result": "Order created in AUREN and projected into RECON with idempotency protection.",
            "required_permission": "recovery:execute",
            "items": [{"variant_id": "DEMO-SIM-01", "quantity": 1, "unit_price_paise": 450000, "line_total_paise": 450000}],
            "missing_evidence": [],
            "stale": False,
            "offset_min": 28,
        },
        {
            "key": "sc_02",
            "txn_id": "txn_sc_02_inv_conflict",
            "prov_txn_id": "pay_sc_02_inv_conflict",
            "mref": "AUR-SC-02",
            "corr_id": "showcase-sc02-inv-conflict",
            "amount": Decimal("7250.00"),
            "currency": "INR",
            "payment_status": "PENDING",
            "payment_method": "CARD",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "ICICI-PG",
            "attempt_number": 1,
            "order": None,
            "incident_id": "inc_sc_02_inv_conflict",
            "incident_type": "INVENTORY_CONFLICT",
            "severity": "HIGH",
            "description": "Inventory reservation conflict blocked checkout for AUR-SC-02 while stock hold remained active.",
            "recovery_id": "rec_sc_02_inv_conflict",
            "operation_type": "RELEASE_INVENTORY",
            "target": "auren_commerce_api",
            "proposed_action": "Release orphaned inventory reservation for AUR-SC-02 via AUREN internal API",
            "risk": "LOW",
            "reason": "No confirmed order depends on this reservation hold.",
            "expected_result": "Reserved stock returned to available pool.",
            "required_permission": "recovery:execute",
            "items": [],
            "missing_evidence": [],
            "stale": False,
            "offset_min": 24,
        },
        {
            "key": "sc_03",
            "txn_id": "txn_sc_03_ship_failed",
            "prov_txn_id": "pay_sc_03_ship_failed",
            "mref": "AUR-SC-03",
            "corr_id": "showcase-sc03-ship-failed",
            "amount": Decimal("3199.00"),
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "payment_method": "NETBANKING",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "SBI-NB",
            "attempt_number": 1,
            "order": {
                "id": "ord_sc_03_ship_failed",
                "amount": Decimal("3199.00"),
                "currency": "INR",
                "order_status": "CONFIRMED",
            },
            "incident_id": "inc_sc_03_ship_failed",
            "incident_type": "SHIPMENT_CREATION_FAILED",
            "severity": "MEDIUM",
            "description": "Payment ₹3,199.00 and order AUR-SC-03 are confirmed, but carrier shipment dispatch failed (CARRIER_TIMEOUT).",
            "recovery_id": "rec_sc_03_ship_failed",
            "operation_type": "RETRY_SHIPMENT_DISPATCH",
            "target": "fulfilment_service",
            "proposed_action": "Escalate to fulfilment operations and retry carrier shipment dispatch for AUR-SC-03",
            "risk": "LOW",
            "reason": "Order is confirmed; carrier API timed out during AWB allocation.",
            "expected_result": "Carrier AWB generated after fulfilment team verifies manifest.",
            "required_permission": "recovery:execute",
            "items": [],
            "missing_evidence": ["Carrier dispatch acknowledgement / AWB"],
            "stale": False,
            "offset_min": 20,
        },
        {
            "key": "sc_04",
            "txn_id": "txn_sc_04_pending_pay",
            "prov_txn_id": "pay_sc_04_pending_pay",
            "mref": "AUR-SC-04",
            "corr_id": "showcase-sc04-pending-pay",
            "amount": Decimal("2499.00"),
            "currency": "INR",
            "payment_status": "PENDING",
            "payment_method": "UPI",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "Axis-UPI",
            "attempt_number": 1,
            "order": None,
            "incident_id": "inc_sc_04_pending_pay",
            "incident_type": "PENDING_PAYMENT_UNCERTAIN",
            "severity": "MEDIUM",
            "description": "UPI payment ₹2,499.00 for AUR-SC-04 remains PENDING at gateway; order is not yet created.",
            "recovery_id": "rec_sc_04_pending_pay",
            "operation_type": "MONITOR_PENDING",
            "target": "payment_gateway",
            "proposed_action": "Wait and poll IndiPay-SIM settlement status for AUR-SC-04 before taking action",
            "risk": "LOW",
            "reason": "Payment is still in-flight; reconstructing or refunding now would be unsafe.",
            "expected_result": "Final gateway webhook settles transaction to SUCCEEDED or FAILED.",
            "required_permission": "recovery:execute",
            "items": [],
            "missing_evidence": ["Final PSP settlement confirmation (SUCCEEDED/FAILED)"],
            "stale": False,
            "offset_min": 16,
        },
        {
            "key": "sc_05",
            "txn_id": "txn_sc_05_dup_capture",
            "prov_txn_id": "pay_sc_05_dup_capture",
            "mref": "AUR-SC-05",
            "corr_id": "showcase-sc05-dup-capture",
            "amount": Decimal("5400.00"),
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "payment_method": "CARD",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "HDFC-PG",
            "attempt_number": 2,
            "order": {
                "id": "ord_sc_05_dup_capture",
                "amount": Decimal("5400.00"),
                "currency": "INR",
                "order_status": "CONFIRMED",
            },
            "incident_id": "inc_sc_05_dup_capture",
            "incident_type": "DUPLICATE_PAYMENT",
            "severity": "HIGH",
            "description": "Duplicate payment reference detected on attempt #2 for ₹5,400.00 (AUR-SC-05); second capture settlement is unconfirmed.",
            "recovery_id": "rec_sc_05_dup_capture",
            "operation_type": "VOID_OR_REFUND",
            "target": "payment_gateway",
            "proposed_action": "Escalate to PSP reconciliation and void/refund duplicate capture only if dual settlement is confirmed",
            "risk": "HIGH",
            "reason": "Second gateway attempt logged without confirmed dual settlement.",
            "expected_result": "Customer protected from double-charge without premature refund loss.",
            "required_permission": "recovery:refund",
            "items": [],
            "missing_evidence": ["PSP settlement batch proof of dual capture"],
            "stale": False,
            "offset_min": 12,
        },
        {
            "key": "sc_06",
            "txn_id": "txn_sc_06_failed_pay",
            "prov_txn_id": "pay_sc_06_failed_pay",
            "mref": "AUR-SC-06",
            "corr_id": "showcase-sc06-failed-pay",
            "amount": Decimal("1850.00"),
            "currency": "INR",
            "payment_status": "FAILED",
            "payment_method": "UPI",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "Kotak-UPI",
            "attempt_number": 1,
            "order": None,
            "incident_id": "inc_sc_06_failed_pay",
            "incident_type": "FAILED_PAYMENT",
            "severity": "LOW",
            "description": "Payment ₹1,850.00 definitively failed (U16_BANK_DECLINED) with no order created and zero captured funds.",
            "recovery_id": "rec_sc_06_failed_pay",
            "operation_type": "NOTIFY_OR_CLOSE",
            "target": "auren_commerce_api",
            "proposed_action": "Confirm failed payment state and close incident AUR-SC-06 with customer notification",
            "risk": "LOW",
            "reason": "Zero funds captured; no order reconstruction or refund permitted.",
            "expected_result": "Incident closed cleanly with full audit trail.",
            "required_permission": "recovery:execute",
            "items": [],
            "missing_evidence": [],
            "stale": False,
            "offset_min": 9,
        },
        {
            "key": "sc_07",
            "txn_id": "txn_sc_07_curr_mismatch",
            "prov_txn_id": "pay_sc_07_curr_mismatch",
            "mref": "AUR-SC-07",
            "corr_id": "showcase-sc07-curr-mismatch",
            "amount": Decimal("6800.00"),
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "payment_method": "CARD",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "ICICI-PG",
            "attempt_number": 1,
            "order": {
                "id": "ord_sc_07_curr_mismatch",
                "amount": Decimal("82.00"),
                "currency": "USD",
                "order_status": "CONFIRMED",
            },
            "incident_id": "inc_sc_07_curr_mismatch",
            "incident_type": "AMOUNT_MISMATCH",
            "severity": "HIGH",
            "description": "Currency/amount mismatch: payment captured ₹6,800.00 INR while order AUR-SC-07 recorded 82.00 USD.",
            "recovery_id": "rec_sc_07_curr_mismatch",
            "operation_type": "RECONCILE_RECORD",
            "target": "recon_ledger",
            "proposed_action": "Reject automated recovery and block until finance reconciles INR vs USD discrepancy",
            "risk": "HIGH",
            "reason": "Currency mismatch blocks automated financial recovery.",
            "expected_result": "Operator rejects unsafe plan; finance investigates pricing/FX mismatch.",
            "required_permission": "recovery:execute",
            "items": [],
            "missing_evidence": ["FX/pricing reconciliation confirmation from finance"],
            "stale": False,
            "offset_min": 6,
        },
        {
            "key": "sc_08",
            "txn_id": "txn_sc_08_stale_ev",
            "prov_txn_id": "pay_sc_08_stale_ev",
            "mref": "AUR-SC-08",
            "corr_id": "showcase-sc08-stale-ev",
            "amount": Decimal("4950.00"),
            "currency": "INR",
            "payment_status": "SUCCEEDED",
            "payment_method": "UPI",
            "gateway_name": "IndiPay-SIM",
            "psp_bank": "HDFC-UPI",
            "attempt_number": 1,
            "order": {
                "id": "ord_sc_08_stale_ev",
                "amount": Decimal("4950.00"),
                "currency": "INR",
                "order_status": "CONFIRMED",
            },
            "incident_id": "inc_sc_08_stale_ev",
            "incident_type": "STALE_EVIDENCE_PRECONDITION",
            "severity": "HIGH",
            "description": "Initial diagnosis proposed order reconstruction when order was missing, but order.created (CONFIRMED) has since arrived.",
            "recovery_id": "rec_sc_08_stale_ev",
            "operation_type": "RECONSTRUCT_ORDER",
            "target": "auren_commerce_api",
            "proposed_action": "Stale plan: Reconstruct missing AUREN order AUR-SC-08 (requires rejection & re-investigation)",
            "risk": "HIGH",
            "reason": "Evidence changed after diagnosis; executing stale plan would conflict with confirmed order.",
            "expected_result": "Operator rejects stale proposal; fresh investigation resolves incident.",
            "required_permission": "recovery:execute",
            "items": [{"variant_id": "DEMO-SIM-02", "quantity": 1, "unit_price_paise": 495000, "line_total_paise": 495000}],
            "missing_evidence": ["Fresh investigation snapshot matching current CONFIRMED order state"],
            "stale": True,
            "offset_min": 3,
        },
    ]


def seed_showcase_pack(db: Session, *, triggered_by: str = "system") -> dict:
    """Seed the 8 isolated DEMO_SHOWCASE scenarios idempotently."""
    now = utc_now()
    defs = _showcase_definitions()
    created = 0
    existing = 0

    for spec in defs:
        if db.get(Transaction, spec["txn_id"]):
            existing += 1
            continue

        ts = now - timedelta(minutes=spec["offset_min"])
        txn = Transaction(
            id=spec["txn_id"],
            provider_transaction_id=spec["prov_txn_id"],
            merchant_reference=spec["mref"],
            idempotency_key=f"idem_{spec['key']}",
            correlation_id=spec["corr_id"],
            amount=spec["amount"],
            currency=spec["currency"],
            payment_status=spec["payment_status"],
            payment_method=spec["payment_method"],
            gateway_name=spec["gateway_name"],
            psp_bank=spec["psp_bank"],
            attempt_number=spec["attempt_number"],
            response_time_ms=145,
            is_synthetic=True,
            data_origin=SHOWCASE_DATA_ORIGIN,
            created_at=ts,
            updated_at=ts,
        )
        db.add(txn)

        if spec["order"]:
            o = spec["order"]
            db.add(
                Order(
                    id=o["id"],
                    merchant_reference=spec["mref"],
                    provider_transaction_id=spec["prov_txn_id"],
                    idempotency_key=f"idem_{spec['key']}",
                    correlation_id=spec["corr_id"],
                    amount=o["amount"],
                    currency=o["currency"],
                    order_status=o["order_status"],
                    is_synthetic=True,
                    data_origin=SHOWCASE_DATA_ORIGIN,
                    created_at=ts + timedelta(seconds=1),
                )
            )

        db.flush()

        envelope = {
            "event_id": f"evt_{spec['key']}",
            "event_type": "order.creation_failed" if spec["incident_type"] == "MISSING_ORDER" else "payment.event",
            "merchant_reference": spec["mref"],
            "correlation_id": spec["corr_id"],
            "payment_reference": spec["prov_txn_id"],
            "currency": spec["currency"],
            "payload": {
                "source_system": SHOWCASE_DATA_ORIGIN,
                "merchant_reference": spec["mref"],
                "items": spec["items"],
            },
        }
        evidence = {
            "source_system": SHOWCASE_DATA_ORIGIN,
            "scenario_key": spec["key"],
            "auren_envelope": envelope,
            "checks": {
                "payment_provider": {"status": "verified" if spec["payment_status"] == "SUCCEEDED" else "pending"},
                "order_database": {"status": "verified" if spec["order"] else "failed"},
            },
            **(
                {
                    "diagnosis_stale": True,
                    "stale_reason": "Order record arrived (CONFIRMED) after initial MISSING_ORDER diagnosis.",
                }
                if spec["stale"]
                else {}
            ),
        }
        decision = derive_decision_recommendation(
            incident_type=spec["incident_type"],
            payment_status=spec["payment_status"],
            order_status=spec["order"]["order_status"] if spec["order"] else "MISSING",
            operation_type=spec["operation_type"],
            is_stale=spec["stale"],
            currency_mismatch=(spec["incident_type"] == "AMOUNT_MISMATCH"),
            duplicate_unconfirmed=(spec["incident_type"] == "DUPLICATE_PAYMENT"),
            missing_evidence=spec["missing_evidence"],
        )

        inc = Incident(
            id=spec["incident_id"],
            transaction_id=txn.id,
            incident_type=spec["incident_type"],
            severity=spec["severity"],
            status="AWAITING_APPROVAL",
            description=spec["description"],
            evidence_json=json.dumps(evidence),
            detected_at=ts + timedelta(seconds=2),
            updated_at=ts + timedelta(seconds=2),
        )
        db.add(inc)
        db.flush()

        ev_version = (
            "stale_prior_ev_000000000000"
            if spec["stale"]
            else compute_evidence_version(db, txn, inc)
        )

        rca = {
            "primary_hypothesis": spec["description"],
            "supporting_evidence": [
                f"Payment status={spec['payment_status']} ({spec['amount']} {spec['currency']}) via {spec['payment_method']}",
                f"Order status={spec['order']['order_status'] if spec['order'] else 'MISSING'}",
                f"Correlation ID={spec['corr_id']}",
            ],
            "contradicting_evidence": (
                ["Order record is now CONFIRMED, contradicting earlier MISSING_ORDER diagnosis"]
                if spec["stale"]
                else []
            ),
            "alternative_hypotheses": [],
            "confidence_evidence_strength": "HIGH" if not spec["missing_evidence"] else "MEDIUM",
            "affected_services": ["auren-commerce", "payment-gateway", "recon-projection"],
            "business_impact": spec["reason"],
            "affected_transaction_count": 1,
            "missing_evidence": decision["missing_evidence"],
            "recommended_recovery": spec["proposed_action"],
            "verification_criteria": [spec["expected_result"]],
            "facts_vs_hypotheses": {
                "verified_facts": [
                    f"Transaction {spec['mref']} payment_status={spec['payment_status']}",
                    f"Order state={spec['order']['order_status'] if spec['order'] else 'MISSING'}",
                ],
                "hypotheses": [spec["reason"]],
            },
            "analysis_mode": "DEMO_SHOWCASE",
            "decision_recommendation": decision,
        }
        inc.rca_json = json.dumps(rca)
        inc.agent_trace_json = json.dumps(
            [
                {"agent": "Orchestrator", "status": "COMPLETED", "summary": f"Evaluated showcase scenario {spec['key']}"},
                {"agent": "Recovery Planner", "status": "COMPLETED", "summary": f"Recommended decision: {decision['recommended_decision']}"},
            ]
        )

        rec = Recovery(
            id=spec["recovery_id"],
            incident_id=inc.id,
            idempotency_key=f"idem_rec_{spec['key']}",
            proposed_action=spec["proposed_action"],
            operation_type=spec["operation_type"],
            target=spec["target"],
            reason=spec["reason"],
            expected_result=spec["expected_result"],
            risk=spec["risk"],
            required_permission=spec["required_permission"],
            approval_status="PENDING",
            execution_status="NOT_STARTED",
            verification_status="PENDING",
            checkpoint_json=json.dumps({"evidence_version": ev_version}),
            created_at=ts + timedelta(seconds=3),
            updated_at=ts + timedelta(seconds=3),
        )
        db.add(rec)

        db.add(
            ApplicationLog(
                id=f"log_{spec['key']}_{uuid.uuid4().hex[:6]}",
                service_name="demo-showcase",
                level="WARNING" if spec["severity"] in ("HIGH", "MEDIUM") else "INFO",
                message=f"[DEMO SHOWCASE] {spec['description']}",
                correlation_id=spec["corr_id"],
                transaction_id=txn.id,
                timestamp=ts,
            )
        )
        db.add(
            KafkaEvent(
                id=f"kevt_{spec['key']}_{uuid.uuid4().hex[:6]}",
                topic="recon.transactions.events",
                consumer_group="recon-incident-investigation",
                event_id=f"evt_{spec['key']}",
                correlation_id=spec["corr_id"],
                transaction_id=txn.id,
                order_id=spec["order"]["id"] if spec["order"] else None,
                status="CONSUMED",
                lag_count=0,
                timestamp=ts + timedelta(seconds=1),
            )
        )
        db.add(
            AuditLog(
                id=f"aud_{spec['key']}_{uuid.uuid4().hex[:6]}",
                incident_id=inc.id,
                actor=triggered_by,
                action="DEMO_SHOWCASE_SEEDED",
                details_json=json.dumps({"scenario": spec["key"], "recommended_decision": decision["recommended_decision"]}),
                created_at=ts + timedelta(seconds=3),
            )
        )
        created += 1

    db.commit()
    return {
        "seeded": created,
        "already_present": existing,
        "total_showcase_scenarios": len(defs),
    }


def reset_showcase_pack(db: Session, *, triggered_by: str = "system") -> dict:
    """Remove ONLY DEMO_SHOWCASE records, preserving all AUREN and historical SYNTHETIC data."""
    txn_ids = db.scalars(
        select(Transaction.id).where(Transaction.data_origin == SHOWCASE_DATA_ORIGIN)
    ).all()
    if txn_ids:
        db.execute(delete(ApplicationLog).where(ApplicationLog.correlation_id.like(f"{SHOWCASE_CORR_PREFIX}%")))
        db.execute(delete(KafkaEvent).where(KafkaEvent.correlation_id.like(f"{SHOWCASE_CORR_PREFIX}%")))
        db.execute(delete(AurenCorrelationState).where(AurenCorrelationState.correlation_id.like(f"{SHOWCASE_CORR_PREFIX}%")))
        db.execute(delete(Order).where(Order.data_origin == SHOWCASE_DATA_ORIGIN))
        db.execute(delete(Transaction).where(Transaction.data_origin == SHOWCASE_DATA_ORIGIN))
        db.commit()
    return {"removed_transactions": len(txn_ids), "triggered_by": triggered_by}


def get_showcase_status(db: Session) -> dict:
    rows = db.scalars(
        select(Transaction)
        .where(Transaction.data_origin == SHOWCASE_DATA_ORIGIN)
        .order_by(Transaction.created_at.desc())
    ).all()
    return {
        "count": len(rows),
        "transaction_ids": [r.id for r in rows],
    }
