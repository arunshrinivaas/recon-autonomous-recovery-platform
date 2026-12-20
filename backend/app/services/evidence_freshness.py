"""Canonical evidence fingerprinting, transactional incident locking, and approval binding."""

import hashlib
import json
import uuid
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.indian_commerce import (
    InventoryReservation,
    RefundRecord,
    ShipmentRecord,
)
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.repositories.order_repository import OrderRepository

UNRESOLVED_STATUSES = {"OPEN", "INVESTIGATING", "AWAITING_APPROVAL"}


def _norm_decimal(val: object) -> str:
    try:
        d = Decimal(str(val))
        return format(d.quantize(Decimal("0.01")), "f")
    except (InvalidOperation, ValueError, TypeError):
        return "0.00"


def build_canonical_evidence_snapshot(
    db: Session,
    txn: Transaction,
    incident: Incident,
    recovery: Recovery | None = None,
) -> dict:
    """Build an allowlisted, deterministic, PII-free snapshot of material evidence."""
    orders = OrderRepository(db).find_matching_orders(
        txn.provider_transaction_id, txn.merchant_reference, txn.idempotency_key
    )
    try:
        ev = json.loads(incident.evidence_json or "{}")
    except Exception:
        ev = {}
    envelope = ev.get("auren_envelope") or {}
    payload = envelope.get("payload") or {}

    raw_items = payload.get("items")
    norm_items: list[dict] = []
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict):
                norm_items.append(
                    {
                        "variant_id": str(item.get("variant_id") or "").strip(),
                        "quantity": item.get("quantity"),
                        "unit_price_paise": item.get("unit_price_paise"),
                        "line_total_paise": item.get("line_total_paise"),
                        "currency": str(
                            item.get("currency") or payload.get("currency") or txn.currency
                        ).upper(),
                    }
                )
        norm_items.sort(key=lambda x: (x["variant_id"], str(x["quantity"])))

    corr_key = txn.correlation_id or txn.merchant_reference
    inv_rows = (
        db.scalars(
            select(InventoryReservation).where(
                InventoryReservation.correlation_id == corr_key
            )
        ).all()
        if corr_key
        else []
    )
    refund_rows = db.scalars(
        select(RefundRecord).where(RefundRecord.transaction_id == txn.id)
    ).all()
    order_ids = [o.id for o in orders]
    ship_rows = (
        db.scalars(
            select(ShipmentRecord).where(ShipmentRecord.order_id.in_(order_ids))
        ).all()
        if order_ids
        else []
    )

    rec = recovery or db.scalar(
        select(Recovery).where(Recovery.incident_id == incident.id)
    )
    recovery_block = (
        {
            "id": rec.id,
            "operation_type": str(rec.operation_type).upper(),
            "target": str(rec.target),
            "idempotency_key": str(rec.idempotency_key),
            "proposed_action": str(rec.proposed_action),
        }
        if rec
        else None
    )

    return {
        "payment": {
            "payment_status": str(txn.payment_status).upper(),
            "amount": _norm_decimal(txn.amount),
            "currency": str(txn.currency).upper(),
            "merchant_reference": str(txn.merchant_reference),
            "correlation_id": str(txn.correlation_id or ""),
        },
        "incident_type": str(incident.incident_type).upper(),
        "orders": sorted(
            [
                {
                    "id": o.id,
                    "order_status": str(o.order_status).upper(),
                    "amount": _norm_decimal(o.amount),
                    "currency": str(o.currency).upper(),
                }
                for o in orders
            ],
            key=lambda x: x["id"],
        ),
        "auren_items": norm_items,
        "auren_release_params": {
            "variant_id": str(payload.get("variant_id") or "").strip(),
            "requested_quantity": payload.get("requested_quantity")
            if payload.get("requested_quantity") is not None
            else payload.get("quantity"),
        },
        "inventory_reservations": sorted(
            [
                {
                    "id": r.id,
                    "sku": r.sku,
                    "quantity": int(r.quantity),
                    "status": str(r.status).upper(),
                }
                for r in inv_rows
            ],
            key=lambda x: x["id"],
        ),
        "refunds": sorted(
            [
                {
                    "id": r.id,
                    "refund_amount": _norm_decimal(r.refund_amount),
                    "currency": str(r.currency).upper(),
                    "status": str(r.status).upper(),
                }
                for r in refund_rows
            ],
            key=lambda x: x["id"],
        ),
        "shipments": sorted(
            [
                {
                    "id": s.id,
                    "order_id": s.order_id,
                    "shipment_status": str(s.shipment_status).upper(),
                }
                for s in ship_rows
            ],
            key=lambda x: x["id"],
        ),
        "recovery": recovery_block,
        "provenance": {
            "source_system": str(ev.get("source_system") or txn.data_origin or "RECON"),
            "event_version": str(envelope.get("event_version") or "1.0"),
        },
    }


def compute_evidence_version(
    db: Session,
    txn: Transaction,
    incident: Incident,
    recovery: Recovery | None = None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint of the canonical evidence snapshot."""
    snapshot = build_canonical_evidence_snapshot(db, txn, incident, recovery=recovery)
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def compute_recovery_binding_hash(recovery: Recovery, evidence_version: str) -> str:
    """Bind approval to exact recovery identity, operation, target, parameters, and evidence version."""
    binding = {
        "incident_id": recovery.incident_id,
        "recovery_id": recovery.id,
        "operation_type": str(recovery.operation_type).upper(),
        "target": str(recovery.target),
        "idempotency_key": str(recovery.idempotency_key),
        "proposed_action": str(recovery.proposed_action),
        "evidence_version": evidence_version,
    }
    raw = json.dumps(binding, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def is_diagnosis_stale(
    db: Session,
    txn: Transaction,
    incident: Incident,
    recovery: Recovery | None = None,
) -> tuple[bool, str]:
    """Return (stale, reason) if evidence changed since investigation or diagnosis was marked stale."""
    try:
        ev = json.loads(incident.evidence_json or "{}")
    except Exception:
        ev = {}
    if ev.get("diagnosis_stale"):
        return True, str(
            ev.get("stale_reason")
            or "Diagnosis marked stale due to updated transaction/order evidence."
        )
    recorded = ev.get("evidence_version")
    if not recorded:
        return False, "No prior evidence version recorded."
    current = compute_evidence_version(db, txn, incident, recovery=recovery)
    if recorded != current:
        return (
            True,
            f"Underlying evidence changed (recorded={recorded}, current={current}).",
        )
    return False, f"Evidence fresh ({current})."


def refresh_unresolved_incidents_on_evidence_change(
    db: Session,
    txn: Transaction,
    *,
    envelope: dict | None = None,
    orchestrator_inst=None,
) -> list[str]:
    """Lock unresolved incidents in deterministic order, detect stale evidence, and re-investigate."""
    incident_ids = db.scalars(
        select(Incident.id)
        .where(
            Incident.transaction_id == txn.id,
            Incident.status.in_(UNRESOLVED_STATUSES),
        )
        .order_by(Incident.id.asc())
    ).all()
    if not incident_ids:
        return []

    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    refreshed: list[str] = []
    to_investigate: list[Incident] = []

    for inc_id in incident_ids:
        with db.begin_nested():
            inc_stmt = select(Incident).where(Incident.id == inc_id)
            if is_pg:
                inc_stmt = inc_stmt.with_for_update()
            inc = db.scalar(inc_stmt)
            if not inc or inc.status not in UNRESOLVED_STATUSES:
                continue

            # Lock recovery rows in deterministic order after Incident lock
            rec_stmt = (
                select(Recovery)
                .where(Recovery.incident_id == inc.id)
                .order_by(Recovery.id.asc())
            )
            if is_pg:
                rec_stmt = rec_stmt.with_for_update()
            rec = db.scalar(rec_stmt)

            db.refresh(txn)
            try:
                ev = json.loads(inc.evidence_json or "{}")
            except Exception:
                ev = {}

            if envelope and (not ev.get("auren_envelope") or envelope.get("payload")):
                ev["auren_envelope"] = envelope
                inc.evidence_json = json.dumps(ev)

            stale, reason = is_diagnosis_stale(db, txn, inc, recovery=rec)
            upgraded = False
            if (
                txn.payment_status.upper() == "SUCCEEDED"
                and inc.incident_type == "ORDER_CREATION_FAILED"
            ):
                inc.incident_type = "MISSING_ORDER"
                inc.severity = "HIGH"
                upgraded = True

            if not stale and not upgraded:
                continue

            if inc.rca_json:
                prior = ev.get("prior_diagnoses") or []
                prior.append(
                    {
                        "replaced_at": utc_now().isoformat(),
                        "reason": reason,
                        "rca_json": inc.rca_json,
                    }
                )
                ev["prior_diagnoses"] = prior[-5:]

            ev["diagnosis_stale"] = True
            ev["stale_reason"] = reason
            inc.evidence_json = json.dumps(ev)
            inc.updated_at = utc_now()

            if (
                rec
                and rec.execution_status not in ("COMPLETED", "EXECUTING")
                and rec.verification_status != "VERIFIED"
            ):
                if rec.approval_status == "APPROVED":
                    rec.approval_status = "PENDING"
                    rec.approver_identity = None
                    rec.approved_at = None
                    rec.approval_expires_at = None
                    db.add(
                        AuditLog(
                            id=f"aud_{uuid.uuid4().hex[:12]}",
                            incident_id=inc.id,
                            actor="evidence_freshness_guard",
                            action="RECOVERY_APPROVAL_INVALIDATED_EVIDENCE_CHANGED",
                            details_json=json.dumps({"reason": reason}),
                            created_at=utc_now(),
                        )
                    )
                if (
                    txn.payment_status.upper() == "SUCCEEDED"
                    and inc.incident_type == "MISSING_ORDER"
                ):
                    rec.operation_type = "RECONSTRUCT_ORDER"
                    rec.target = (
                        "auren_commerce_api"
                        if txn.data_origin == "AUREN"
                        else "orders_db"
                    )
                    rec.idempotency_key = f"idem_{inc.id}_reconstruct_order"
                    rec.proposed_action = (
                        f"Reconstruct missing AUREN order {txn.merchant_reference} via authenticated internal API"
                        if txn.data_origin == "AUREN"
                        else f"Reconstruct missing order for {txn.merchant_reference}"
                    )
                    rec.required_permission = "recovery:execute"
                    rec.risk = "MEDIUM"
                rec.updated_at = utc_now()

            db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=inc.id,
                    actor="evidence_freshness_guard",
                    action="DIAGNOSIS_MARKED_STALE_AND_REFRESHED",
                    details_json=json.dumps(
                        {"reason": reason, "payment_status": txn.payment_status}
                    ),
                    created_at=utc_now(),
                )
            )
            db.flush()
            to_investigate.append(inc)

    for inc in to_investigate:
        if orchestrator_inst is not None:
            orchestrator_inst.investigate(db, inc)
        refreshed.append(inc.id)

    return refreshed
