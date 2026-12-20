"""External AUREN commerce event projection and lifecycle correlation for RECON."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.auren_correlation import AurenCorrelationState
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.anomaly_detector import DetectedAnomaly
from backend.app.services.evidence_freshness import (
    compute_evidence_version,
    refresh_unresolved_incidents_on_evidence_change,
)
from backend.app.services.incident_service import UNRESOLVED_STATUSES, IncidentService
from backend.app.services.reconciliation_engine import ReconciliationEngine


SUPPORTED_AUREN_EVENT_VERSION = "1.0"

SUPPORTED_AUREN_EVENT_TYPES = frozenset(
    {
        "payment.initiated",
        "payment.pending",
        "payment.succeeded",
        "payment.failed",
        "order.created",
        "order.creation_failed",
        "order.cancelled",
        "inventory.reserved",
        "inventory.reservation_failed",
        "inventory.released",
        "shipment.creation_failed",
        "shipment.retried",
    }
)


def _upsert_correlation_state(
    db: Session,
    *,
    mref: str,
    corr_id: str,
    txn_id: str | None = None,
    payment_state: str | None = None,
    order_state: str | None = None,
    grace_seconds: int = 0,
    resolution_state: str | None = None,
    occurred_at: datetime | None = None,
) -> AurenCorrelationState:
    """Upsert durable per-merchant_reference correlation & grace-deadline state."""
    stmt = select(AurenCorrelationState).where(
        AurenCorrelationState.merchant_reference == mref
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    now = utc_now()
    if not row:
        first_seen = occurred_at or now
        candidate = AurenCorrelationState(
            id=f"acor_{uuid.uuid4().hex[:12]}",
            merchant_reference=mref,
            correlation_id=corr_id,
            transaction_id=txn_id,
            payment_state=payment_state or "UNKNOWN",
            order_state=order_state or "UNKNOWN",
            first_seen_at=first_seen,
            deadline_at=None,
            last_evaluated_at=now,
            resolution_state=resolution_state or "OPEN",
            updated_at=now,
        )
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            row = candidate
        except IntegrityError:
            row = db.scalar(stmt)
            if not row:
                raise

    if row is not None and row.id != getattr(locals().get("candidate"), "id", None):
        if txn_id:
            row.transaction_id = txn_id
        if corr_id:
            row.correlation_id = corr_id
        if payment_state:
            # Monotonic protection: never regress SUCCEEDED/FAILED to INITIATED/PENDING
            if not (row.payment_state in ("SUCCEEDED", "FAILED") and payment_state in ("INITIATED", "PENDING")):
                row.payment_state = payment_state
        if order_state:
            row.order_state = order_state
        row.last_evaluated_at = now
        row.updated_at = now

    if resolution_state:
        row.resolution_state = resolution_state
        if resolution_state in ("RECONCILED", "CLOSED", "INCIDENT_RAISED"):
            row.deadline_at = None
    elif row.payment_state == "SUCCEEDED" and row.order_state == "CREATED":
        row.resolution_state = "RECONCILED"
        row.deadline_at = None
    elif row.payment_state == "SUCCEEDED" and row.order_state == "UNKNOWN":
        if row.resolution_state not in ("INCIDENT_RAISED", "RECONCILED", "CLOSED"):
            row.resolution_state = "AWAITING_ORDER"
            if row.deadline_at is None:
                row.deadline_at = now + timedelta(seconds=max(0, grace_seconds))
    elif row.payment_state in ("INITIATED", "PENDING"):
        if row.resolution_state == "OPEN":
            row.deadline_at = None

    db.flush()
    return row


def evaluate_expired_auren_correlations(
    db: Session,
    *,
    orchestrator_inst=None,
    consumer_lag: int | None = None,
) -> int:
    """Evaluate AUREN correlation rows whose grace deadline has expired without an order."""
    now = utc_now()
    stmt = select(AurenCorrelationState).where(
        AurenCorrelationState.resolution_state == "AWAITING_ORDER",
        AurenCorrelationState.deadline_at.is_not(None),
        AurenCorrelationState.deadline_at <= now,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    expired = db.scalars(stmt).all()
    if not expired:
        return 0

    orch = orchestrator_inst or orchestrator
    raised = 0
    for corr in expired:
        corr.last_evaluated_at = now
        corr.updated_at = now
        txn = (
            db.get(Transaction, corr.transaction_id)
            if corr.transaction_id
            else db.scalar(
                select(Transaction).where(
                    Transaction.merchant_reference == corr.merchant_reference
                )
            )
        )
        if not txn:
            corr.resolution_state = "CLOSED"
            corr.deadline_at = None
            continue

        # Re-check authoritative projected orders before raising any incident
        outcome = ReconciliationEngine(db).reconcile_transaction(txn)
        if not outcome.anomalies or len(outcome.match.matched_orders) > 0:
            corr.order_state = "CREATED"
            corr.resolution_state = "RECONCILED"
            corr.deadline_at = None
            _resolve_incidents_if_reconciled(db, txn)
            continue

        if txn.payment_status.upper() != "SUCCEEDED":
            # Never treat PENDING as FAILED
            corr.resolution_state = "OPEN"
            corr.deadline_at = None
            continue

        # Defer MISSING_ORDER if Kafka consumer still has unprocessed lag (up to 60s max cap)
        first_seen = corr.first_seen_at
        if first_seen.tzinfo is None:
            first_seen = first_seen.replace(tzinfo=now.tzinfo)
        if (
            consumer_lag is not None
            and consumer_lag > 0
            and (now - first_seen) < timedelta(seconds=60)
        ):
            corr.deadline_at = now + timedelta(
                seconds=max(5, int(settings.auren_missing_order_grace_seconds or 5))
            )
            continue

        inc_svc = IncidentService(db)
        inc, is_new = inc_svc.create_or_get_unresolved(
            transaction_id=txn.id,
            anomaly=DetectedAnomaly(
                incident_type="MISSING_ORDER",
                severity="HIGH",
                description=(
                    f"AUREN payment {txn.provider_transaction_id} succeeded for {corr.merchant_reference}, "
                    f"but no order.created event arrived before the correlation deadline."
                ),
            ),
            evidence={
                "source_system": "AUREN",
                "correlation_deadline_expired": True,
                "merchant_reference": corr.merchant_reference,
                "correlation_id": corr.correlation_id,
            },
        )
        if is_new or not inc.rca_json:
            orch.investigate(db, inc)
        _ensure_auren_recovery_target(
            db,
            incident=inc,
            operation_type="RECONSTRUCT_ORDER",
            proposed_action=f"Reconstruct missing AUREN order {corr.merchant_reference} via authenticated internal API",
            risk="MEDIUM",
            envelope={
                "merchant_reference": corr.merchant_reference,
                "correlation_id": corr.correlation_id,
                "transaction_id": txn.provider_transaction_id,
            },
        )
        corr.resolution_state = "INCIDENT_RAISED"
        corr.deadline_at = None
        raised += 1

    db.commit()
    return raised


def is_auren_envelope(envelope: dict) -> bool:
    producer = str(envelope.get("producer", "")).upper()
    payload = envelope.get("payload") or {}
    source_sys = str(payload.get("source_system", "")).upper()
    return producer == "AUREN" or source_sys == "AUREN"


def validate_auren_envelope(envelope: dict) -> None:
    """Validate canonical AUREN event envelope before projection."""
    if not isinstance(envelope, dict):
        raise ValueError("AUREN envelope must be a JSON object.")
    if not envelope.get("event_id"):
        raise ValueError("AUREN envelope missing required field 'event_id'.")
    if not envelope.get("event_type"):
        raise ValueError("AUREN envelope missing required field 'event_type'.")
    ver = envelope.get("event_version") or envelope.get("schema_version")
    if ver is not None and str(ver) != SUPPORTED_AUREN_EVENT_VERSION:
        raise ValueError(
            f"Unsupported AUREN event version '{ver}'; expected '{SUPPORTED_AUREN_EVENT_VERSION}'."
        )
    currency = envelope.get("currency")
    if currency is not None and str(currency).upper() != "INR":
        raise ValueError(f"Unsupported AUREN currency '{currency}'; expected 'INR'.")


def _parse_amount_inr(envelope: dict, payload: dict) -> Decimal:
    paise = envelope.get("amount_paise")
    if paise is None:
        paise = payload.get("amount_paise")
    if paise is not None:
        return (Decimal(int(paise)) / Decimal(100)).quantize(Decimal("0.01"))
    amt = payload.get("amount")
    if amt is not None:
        return Decimal(str(amt)).quantize(Decimal("0.01"))
    return Decimal("0.00")


def _parse_occurred_at(envelope: dict) -> datetime:
    raw = envelope.get("occurred_at")
    if isinstance(raw, str) and raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return utc_now()


def _record_kafka_telemetry(
    db: Session,
    *,
    envelope: dict,
    topic: str,
    txn_id: str | None,
    order_id: str | None,
    status: str = "CONSUMED",
    error_detail: str | None = None,
) -> None:
    event_id = str(envelope["event_id"])
    existing = db.scalar(select(KafkaEvent).where(KafkaEvent.event_id == event_id))
    if existing:
        existing.status = status
        existing.error_detail = error_detail
        return
    db.add(
        KafkaEvent(
            id=f"kev_{uuid.uuid4().hex[:12]}",
            topic=topic,
            consumer_group="recon-incident-investigation",
            event_id=event_id,
            correlation_id=str(envelope.get("correlation_id") or ""),
            transaction_id=txn_id,
            order_id=order_id,
            status=status,
            lag_count=0,
            error_detail=error_detail,
            timestamp=utc_now(),
        )
    )
    db.flush()


def _resolve_incidents_if_reconciled(db: Session, txn: Transaction) -> None:
    outcome = ReconciliationEngine(db).reconcile_transaction(txn)
    if not outcome.anomalies:
        open_incs = db.scalars(
            select(Incident).where(
                Incident.transaction_id == txn.id,
                Incident.status.in_(UNRESOLVED_STATUSES),
            )
        ).all()
        for inc in open_incs:
            try:
                ev = json.loads(inc.evidence_json or "{}")
            except Exception:
                ev = {}
            if inc.incident_type == "PAYMENT_STATE_CONTRADICTION" or ev.get("requires_reconciliation"):
                continue
            inc.status = "RESOLVED"
            inc.updated_at = utc_now()


def _ensure_auren_recovery_target(
    db: Session,
    *,
    incident: Incident,
    operation_type: str,
    proposed_action: str,
    risk: str,
    envelope: dict,
) -> None:
    # Preserve original AUREN envelope in incident evidence for traceability
    try:
        ev = json.loads(incident.evidence_json or "{}")
    except Exception:
        ev = {}
    ev["source_system"] = "AUREN"
    if not ev.get("auren_envelope") or envelope.get("payload"):
        ev["auren_envelope"] = envelope
    incident.evidence_json = json.dumps(ev)

    rec = db.scalar(select(Recovery).where(Recovery.incident_id == incident.id))
    if rec:
        rec.target = "auren_commerce_api"
        if operation_type:
            rec.operation_type = operation_type
        if proposed_action:
            rec.proposed_action = proposed_action
        rec.updated_at = utc_now()
    else:
        rec = Recovery(
            id=f"rec_{uuid.uuid4().hex[:12]}",
            incident_id=incident.id,
            idempotency_key=f"idem_auren_{incident.id}",
            proposed_action=proposed_action,
            operation_type=operation_type,
            target="auren_commerce_api",
            reason=incident.description,
            expected_result="Verified state via AUREN internal recovery API",
            risk=risk,
            approval_status="PENDING",
            execution_status="NOT_STARTED",
            verification_status="PENDING",
        )
        db.add(rec)
        incident.status = "AWAITING_APPROVAL"
    db.flush()
    txn = db.get(Transaction, incident.transaction_id)
    if txn:
        ev["evidence_version"] = compute_evidence_version(
            db, txn, incident, recovery=rec
        )
        ev["diagnosis_stale"] = False
        ev["stale_reason"] = None
        incident.evidence_json = json.dumps(ev)


def _record_contradictory_payment_evidence(
    db: Session,
    *,
    txn: Transaction,
    current_status: str,
    incoming_status: str,
    incoming_envelope: dict,
    mref: str,
) -> dict:
    """Preserve last trusted state, record both event IDs/envelopes, and block auto-recovery."""
    existing_con = db.scalar(
        select(Incident).where(
            Incident.transaction_id == txn.id,
            Incident.incident_type == "PAYMENT_STATE_CONTRADICTION",
            Incident.status.in_(UNRESOLVED_STATUSES),
        )
    )
    prior_env = None
    other_unresolved = db.scalars(
        select(Incident).where(
            Incident.transaction_id == txn.id,
            Incident.status.in_(UNRESOLVED_STATUSES),
        )
    ).all()
    for other in other_unresolved:
        try:
            other_ev = json.loads(other.evidence_json or "{}")
            if not prior_env and other_ev.get("auren_envelope"):
                prior_env = other_ev.get("auren_envelope")
        except Exception:
            pass
        # Block any pending/approved non-completed recovery on this transaction while contradiction is active
        other_rec = db.scalar(select(Recovery).where(Recovery.incident_id == other.id))
        if other_rec and other_rec.execution_status not in ("COMPLETED", "CANCELLED"):
            other_rec.execution_status = "AWAITING_MANUAL_INTERVENTION"
            other_rec.verification_status = "BLOCKED"
            other_rec.execution_result = "Blocked due to contradictory payment state events."
            other_rec.updated_at = utc_now()

    if existing_con:
        inc = existing_con
    else:
        inc, _ = IncidentService(db).create_or_get_unresolved(
            transaction_id=txn.id,
            anomaly=DetectedAnomaly(
                incident_type="PAYMENT_STATE_CONTRADICTION",
                severity="HIGH",
                description=(
                    f"Contradictory payment state for {mref}: "
                    f"trusted={current_status}, incoming={incoming_status}"
                ),
            ),
            evidence={"source_system": "AUREN"},
        )

    try:
        ev = json.loads(inc.evidence_json or "{}")
    except Exception:
        ev = {}

    if not prior_env:
        prior_env = ev.get("auren_envelope")
    contradictions = ev.get("contradictory_events") or []
    if prior_env and not any(c.get("event_id") == prior_env.get("event_id") for c in contradictions):
        contradictions.append(
            {
                "event_id": prior_env.get("event_id"),
                "payment_status": current_status,
                "envelope": prior_env,
            }
        )
    contradictions.append(
        {
            "event_id": incoming_envelope.get("event_id"),
            "payment_status": incoming_status,
            "envelope": incoming_envelope,
        }
    )
    ev["source_system"] = "AUREN"
    ev["requires_reconciliation"] = True
    ev["trusted_payment_status"] = current_status
    ev["contradictory_events"] = contradictions
    inc.evidence_json = json.dumps(ev)
    inc.updated_at = utc_now()
    orchestrator.investigate(db, inc)

    return {
        "action": "CONTRADICTION_RECORDED",
        "transaction_id": txn.id,
        "trusted_payment_status": current_status,
        "incoming_payment_status": incoming_status,
        "incident_id": inc.id,
        "requires_reconciliation": True,
    }


def _get_or_create_auren_transaction(
    db: Session,
    *,
    auren_txn_id: str,
    prov_txn_id: str,
    mref: str,
    corr_id: str,
    amount_inr: Decimal,
    currency: str,
    payment_status: str,
    occurred_at: datetime,
) -> tuple[Transaction, bool]:
    """Savepoint-safe lookup/insert for AUREN transactions under concurrent event projection."""
    existing = db.scalar(
        select(Transaction).where(Transaction.provider_transaction_id == prov_txn_id)
    )
    if existing:
        return existing, False

    candidate = Transaction(
        id=auren_txn_id,
        provider_transaction_id=prov_txn_id,
        merchant_reference=mref,
        correlation_id=corr_id,
        amount=amount_inr,
        currency=currency,
        payment_status=payment_status,
        payment_method="SIMULATED",
        gateway_name="AUREN-SIM",
        psp_bank="AUREN-SIM",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=occurred_at,
        updated_at=utc_now(),
    )
    try:
        with db.begin_nested():
            db.add(candidate)
            db.flush()
        return candidate, True
    except IntegrityError:
        existing = db.scalar(
            select(Transaction).where(Transaction.provider_transaction_id == prov_txn_id)
        )
        if not existing:
            raise
        return existing, False


def project_auren_event(
    db: Session,
    envelope: dict,
    *,
    topic: str = "recon.transactions.events",
    grace_seconds: int | None = None,
) -> dict:
    """Project an AUREN domain event into RECON without touching AUREN's database."""
    validate_auren_envelope(envelope)
    event_id = str(envelope["event_id"])
    existing_evt = db.scalar(select(KafkaEvent.id).where(KafkaEvent.event_id == event_id))
    if existing_evt is not None:
        return {"action": "DUPLICATE_EVENT_IGNORED", "event_id": event_id}

    event_type = str(envelope["event_type"]).lower()
    payload = envelope.get("payload") or {}
    mref = str(envelope.get("merchant_reference") or payload.get("merchant_reference") or envelope["aggregate_id"])
    corr_id = str(envelope.get("correlation_id") or mref)
    currency = str(envelope.get("currency") or payload.get("currency") or "INR").upper()
    amount_inr = _parse_amount_inr(envelope, payload)
    occurred_at = _parse_occurred_at(envelope)
    effective_grace = (
        settings.auren_missing_order_grace_seconds if grace_seconds is None else grace_seconds
    )

    prov_txn_id = str(
        envelope.get("transaction_id")
        or envelope.get("payment_reference")
        or payload.get("payment_reference")
        or payload.get("provider_transaction_id")
        or f"auren_ref_{mref}"
    )
    auren_txn_id = f"auren_{prov_txn_id}"[:64]

    db.add(
        ApplicationLog(
            id=f"log_{uuid.uuid4().hex[:12]}",
            service_name="auren-commerce",
            level="ERROR" if "failed" in event_type else "INFO",
            message=f"AUREN event {event_type} for {mref}",
            correlation_id=corr_id,
            transaction_id=auren_txn_id,
            timestamp=occurred_at,
        )
    )

    if event_type in ("payment.initiated", "payment.pending"):
        txn, created = _get_or_create_auren_transaction(
            db,
            auren_txn_id=auren_txn_id,
            prov_txn_id=prov_txn_id,
            mref=mref,
            corr_id=corr_id,
            amount_inr=amount_inr,
            currency=currency,
            payment_status="PENDING",
            occurred_at=occurred_at,
        )
        if created:
            _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=envelope.get("order_id") or payload.get("order_id"))
            _upsert_correlation_state(
                db,
                mref=mref,
                corr_id=corr_id,
                txn_id=txn.id,
                payment_state="INITIATED" if event_type == "payment.initiated" else "PENDING",
                occurred_at=occurred_at,
            )
            return {"action": "PAYMENT_PENDING_PROJECTED", "transaction_id": txn.id, "payment_status": "PENDING"}

        _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=envelope.get("order_id") or payload.get("order_id"))
        _upsert_correlation_state(
            db,
            mref=mref,
            corr_id=corr_id,
            txn_id=txn.id,
            payment_state="INITIATED" if event_type == "payment.initiated" else "PENDING",
            occurred_at=occurred_at,
        )
        cur = txn.payment_status.upper()
        if cur in ("SUCCEEDED", "FAILED"):
            return {"action": "STALE_PENDING_IGNORED", "transaction_id": txn.id, "payment_status": cur}
        return {"action": "IDEMPOTENT_PAYMENT_STATE", "transaction_id": txn.id, "payment_status": cur}

    if event_type in ("payment.succeeded", "payment.failed"):
        target_status = "SUCCEEDED" if event_type == "payment.succeeded" else "FAILED"
        txn, created = _get_or_create_auren_transaction(
            db,
            auren_txn_id=auren_txn_id,
            prov_txn_id=prov_txn_id,
            mref=mref,
            corr_id=corr_id,
            amount_inr=amount_inr,
            currency=currency,
            payment_status=target_status,
            occurred_at=occurred_at,
        )
        if not created:
            cur = txn.payment_status.upper()
            if cur == target_status:
                # Rules 3 & 4: SUCCEEDED -> SUCCEEDED or FAILED -> FAILED (idempotent)
                _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=payload.get("order_id"))
                _resolve_incidents_if_reconciled(db, txn)
                return {"action": "IDEMPOTENT_PAYMENT_STATE", "transaction_id": txn.id, "payment_status": cur}
            elif cur == "PENDING":
                # Rules 1, 2, 7: PENDING -> SUCCEEDED | FAILED
                txn.payment_status = target_status
                txn.amount = amount_inr
                txn.currency = currency
                txn.correlation_id = corr_id
                txn.updated_at = utc_now()
                refresh_unresolved_incidents_on_evidence_change(
                    db,
                    txn,
                    envelope=envelope,
                    orchestrator_inst=orchestrator,
                )
            elif cur in ("SUCCEEDED", "FAILED") and cur != target_status:
                # Rules 5 & 6: SUCCEEDED -> FAILED or FAILED -> SUCCEEDED -> do NOT overwrite; record contradiction
                _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=payload.get("order_id"))
                return _record_contradictory_payment_evidence(
                    db,
                    txn=txn,
                    current_status=cur,
                    incoming_status=target_status,
                    incoming_envelope=envelope,
                    mref=mref,
                )

        _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=payload.get("order_id"))

        outcome = ReconciliationEngine(db).reconcile_transaction(txn)
        if not outcome.anomalies:
            _resolve_incidents_if_reconciled(db, txn)
            _upsert_correlation_state(
                db,
                mref=mref,
                corr_id=corr_id,
                txn_id=txn.id,
                payment_state=txn.payment_status.upper(),
                order_state="CREATED" if len(outcome.match.matched_orders) > 0 else None,
                resolution_state="RECONCILED",
                occurred_at=occurred_at,
            )
            return {"action": "RECONCILED", "transaction_id": txn.id}

        # Check bounded grace period for payment.succeeded when order hasn't arrived yet
        if (
            event_type == "payment.succeeded"
            and len(outcome.match.matched_orders) == 0
            and effective_grace > 0
            and (utc_now() - occurred_at) < timedelta(seconds=effective_grace)
        ):
            _upsert_correlation_state(
                db,
                mref=mref,
                corr_id=corr_id,
                txn_id=txn.id,
                payment_state="SUCCEEDED",
                grace_seconds=effective_grace,
                occurred_at=occurred_at,
            )
            return {"action": "AWAITING_ORDER_GRACE", "transaction_id": txn.id}

        inc_svc = IncidentService(db)
        created_ids = []
        for anomaly in outcome.anomalies:
            inc, is_new = inc_svc.create_or_get_unresolved(
                transaction_id=txn.id,
                anomaly=anomaly,
                evidence={**outcome.evidence, "source_system": "AUREN", "auren_envelope": envelope},
            )
            if is_new or not inc.rca_json:
                orchestrator.investigate(db, inc)
            if anomaly.incident_type == "MISSING_ORDER":
                _ensure_auren_recovery_target(
                    db,
                    incident=inc,
                    operation_type="RECONSTRUCT_ORDER",
                    proposed_action=f"Reconstruct missing AUREN order {mref} via authenticated internal API",
                    risk="MEDIUM",
                    envelope=envelope,
                )
            elif event_type == "payment.failed" or anomaly.incident_type == "FAILED_PAYMENT":
                _ensure_auren_recovery_target(
                    db,
                    incident=inc,
                    operation_type="NOTIFY_OR_CLOSE",
                    proposed_action="Confirm failed payment state; no order reconstruction or refund",
                    risk="LOW",
                    envelope=envelope,
                )
            created_ids.append(inc.id)
        return {"action": "INCIDENT_CREATED", "transaction_id": txn.id, "incidents": created_ids}

    if event_type == "order.created":
        raw_ord_id = str(payload.get("order_id") or envelope["aggregate_id"])
        auren_ord_id = f"auren_ord_{raw_ord_id}"[:64]
        existing_ord = db.get(Order, auren_ord_id)
        if not existing_ord:
            try:
                with db.begin_nested():
                    db.add(
                        Order(
                            id=auren_ord_id,
                            merchant_reference=mref,
                            provider_transaction_id=prov_txn_id,
                            correlation_id=corr_id,
                            amount=amount_inr,
                            currency=currency,
                            order_status=str(payload.get("order_status") or "CONFIRMED"),
                            is_synthetic=False,
                            data_origin="AUREN",
                            created_at=occurred_at,
                        )
                    )
                    db.flush()
            except IntegrityError:
                existing_ord = db.get(Order, auren_ord_id)

        txn, created = _get_or_create_auren_transaction(
            db,
            auren_txn_id=auren_txn_id,
            prov_txn_id=prov_txn_id,
            mref=mref,
            corr_id=corr_id,
            amount_inr=amount_inr,
            currency=currency,
            payment_status="PENDING",
            occurred_at=occurred_at,
        )
        if created:
            _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=auren_ord_id)
            _upsert_correlation_state(
                db,
                mref=mref,
                corr_id=corr_id,
                txn_id=txn.id,
                payment_state="PENDING",
                order_state="CREATED",
                occurred_at=occurred_at,
            )
            return {"action": "ORDER_PROJECTED_AWAITING_PAYMENT", "transaction_id": txn.id, "order_id": auren_ord_id}

        _record_kafka_telemetry(db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=auren_ord_id)
        _resolve_incidents_if_reconciled(db, txn)
        _upsert_correlation_state(
            db,
            mref=mref,
            corr_id=corr_id,
            txn_id=txn.id,
            order_state="CREATED",
            occurred_at=occurred_at,
        )
        return {"action": "ORDER_PROJECTED", "transaction_id": txn.id, "order_id": auren_ord_id}

    if event_type == "inventory.reservation_failed":
        txn = db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        if not txn:
            txn = Transaction(
                id=auren_txn_id,
                provider_transaction_id=prov_txn_id,
                merchant_reference=mref,
                correlation_id=corr_id,
                amount=amount_inr,
                currency=currency,
                payment_status="PENDING",
                payment_method="SIMULATED",
                gateway_name="AUREN-SIM",
                psp_bank="AUREN-SIM",
                is_synthetic=False,
                data_origin="AUREN",
                created_at=occurred_at,
                updated_at=utc_now(),
            )
            db.add(txn)
            db.flush()
        _record_kafka_telemetry(
            db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=None, status="FAILED",
            error_detail=str(payload.get("reason") or "Inventory reservation failed"),
        )
        inc, is_new = IncidentService(db).create_or_get_unresolved(
            transaction_id=txn.id,
            anomaly=DetectedAnomaly(
                incident_type="INVENTORY_CONFLICT",
                severity="HIGH",
                description=str(payload.get("reason") or f"AUREN inventory reservation failed for {mref}"),
            ),
            evidence={"source_system": "AUREN", "auren_envelope": envelope},
        )
        if is_new or not inc.rca_json:
            orchestrator.investigate(db, inc)
        _ensure_auren_recovery_target(
            db,
            incident=inc,
            operation_type="RELEASE_INVENTORY",
            proposed_action=f"Release stuck AUREN inventory reservation for {mref}",
            risk="MEDIUM",
            envelope=envelope,
        )
        return {"action": "INVENTORY_CONFLICT_CREATED", "incident_id": inc.id}

    if event_type == "order.creation_failed":
        txn = db.scalar(
            select(Transaction).where(Transaction.provider_transaction_id == prov_txn_id)
        ) or db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        if not txn:
            txn = Transaction(
                id=auren_txn_id,
                provider_transaction_id=prov_txn_id,
                merchant_reference=mref,
                correlation_id=corr_id,
                amount=amount_inr,
                currency=currency,
                payment_status="PENDING",
                payment_method="SIMULATED",
                gateway_name="AUREN-SIM",
                psp_bank="AUREN-SIM",
                is_synthetic=False,
                data_origin="AUREN",
                created_at=occurred_at,
                updated_at=utc_now(),
            )
            db.add(txn)
            db.flush()

        failure_reason = str(
            envelope.get("failure_reason")
            or payload.get("failure_reason")
            or payload.get("reason")
            or f"AUREN order creation failed for {mref}"
        )
        _record_kafka_telemetry(
            db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=None,
            status="FAILED", error_detail=failure_reason,
        )
        if txn.payment_status.upper() == "SUCCEEDED":
            inc, is_new = IncidentService(db).create_or_get_unresolved(
                transaction_id=txn.id,
                anomaly=DetectedAnomaly(
                    incident_type="MISSING_ORDER",
                    severity="HIGH",
                    description=failure_reason,
                ),
                evidence={"source_system": "AUREN", "auren_envelope": envelope},
            )
            if is_new or not inc.rca_json:
                orchestrator.investigate(db, inc)
            _ensure_auren_recovery_target(
                db,
                incident=inc,
                operation_type="RECONSTRUCT_ORDER",
                proposed_action=f"Reconstruct missing AUREN order {mref} via authenticated internal API",
                risk="MEDIUM",
                envelope=envelope,
            )
        else:
            inc, is_new = IncidentService(db).create_or_get_unresolved(
                transaction_id=txn.id,
                anomaly=DetectedAnomaly(
                    incident_type="ORDER_CREATION_FAILED",
                    severity="MEDIUM",
                    description=failure_reason,
                ),
                evidence={"source_system": "AUREN", "auren_envelope": envelope},
            )
            if is_new or not inc.rca_json:
                orchestrator.investigate(db, inc)
            if txn.payment_status.upper() == "PENDING":
                inc.status = "INVESTIGATING"
                inc.updated_at = utc_now()
        _upsert_correlation_state(
            db,
            mref=mref,
            corr_id=corr_id,
            txn_id=txn.id,
            order_state="CREATION_FAILED",
            resolution_state="INCIDENT_RAISED",
            occurred_at=occurred_at,
        )
        return {"action": "ORDER_CREATION_FAILED_PROJECTED", "transaction_id": txn.id, "incident_id": inc.id}

    if event_type == "order.cancelled":
        raw_ord_id = str(envelope.get("order_id") or payload.get("order_id") or envelope["aggregate_id"])
        auren_ord_id = f"auren_ord_{raw_ord_id}"[:64]
        existing_ord = db.get(Order, auren_ord_id) or db.scalar(
            select(Order).where(Order.merchant_reference == mref)
        )
        if existing_ord:
            existing_ord.order_status = "CANCELLED"
            existing_ord.updated_at = utc_now() if hasattr(existing_ord, "updated_at") else existing_ord.created_at
        txn = db.scalar(
            select(Transaction).where(Transaction.provider_transaction_id == prov_txn_id)
        ) or db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        _record_kafka_telemetry(
            db,
            envelope=envelope,
            topic=topic,
            txn_id=txn.id if txn else auren_txn_id,
            order_id=existing_ord.id if existing_ord else auren_ord_id,
        )
        return {
            "action": "ORDER_CANCELLED_PROJECTED",
            "merchant_reference": mref,
            "order_id": existing_ord.id if existing_ord else auren_ord_id,
        }

    if event_type == "inventory.reserved":
        txn = db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        _record_kafka_telemetry(
            db,
            envelope=envelope,
            topic=topic,
            txn_id=txn.id if txn else auren_txn_id,
            order_id=envelope.get("order_id") or payload.get("order_id"),
        )
        return {"action": "INVENTORY_RESERVED_PROJECTED", "merchant_reference": mref}

    if event_type == "inventory.released":
        txn = db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        _record_kafka_telemetry(
            db,
            envelope=envelope,
            topic=topic,
            txn_id=txn.id if txn else auren_txn_id,
            order_id=envelope.get("order_id") or payload.get("order_id"),
        )
        if txn:
            open_inv = db.scalars(
                select(Incident).where(
                    Incident.transaction_id == txn.id,
                    Incident.incident_type == "INVENTORY_CONFLICT",
                    Incident.status.in_(UNRESOLVED_STATUSES),
                )
            ).all()
            for inc in open_inv:
                inc.status = "RESOLVED"
                inc.resolved_at = utc_now()
                inc.updated_at = utc_now()
        return {"action": "INVENTORY_RELEASED_PROJECTED", "merchant_reference": mref}

    if event_type == "shipment.creation_failed":
        txn = db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        if not txn:
            txn = Transaction(
                id=auren_txn_id,
                provider_transaction_id=prov_txn_id,
                merchant_reference=mref,
                correlation_id=corr_id,
                amount=amount_inr,
                currency=currency,
                payment_status="SUCCEEDED",
                payment_method="SIMULATED",
                gateway_name="AUREN-SIM",
                psp_bank="AUREN-SIM",
                is_synthetic=False,
                data_origin="AUREN",
                created_at=occurred_at,
                updated_at=utc_now(),
            )
            db.add(txn)
            db.flush()
        _record_kafka_telemetry(
            db, envelope=envelope, topic=topic, txn_id=txn.id, order_id=payload.get("order_id"),
            status="FAILED", error_detail=str(payload.get("reason") or "Shipment creation failed"),
        )
        inc, is_new = IncidentService(db).create_or_get_unresolved(
            transaction_id=txn.id,
            anomaly=DetectedAnomaly(
                incident_type="FULFILMENT_FAILURE",
                severity="HIGH",
                description=str(payload.get("reason") or f"AUREN shipment creation failed for {mref}"),
            ),
            evidence={"source_system": "AUREN", "auren_envelope": envelope},
        )
        if is_new or not inc.rca_json:
            orchestrator.investigate(db, inc)
        _ensure_auren_recovery_target(
            db,
            incident=inc,
            operation_type="RETRY_SHIPMENT",
            proposed_action=f"Retry AUREN shipment creation for {mref}",
            risk="LOW",
            envelope=envelope,
        )
        return {"action": "FULFILMENT_FAILURE_CREATED", "incident_id": inc.id}

    if event_type == "shipment.retried":
        order = db.scalar(select(Order).where(Order.merchant_reference == mref))
        if order:
            order.order_status = str(payload.get("order_status") or "SHIPPED").upper()
            order.updated_at = utc_now()
        _record_kafka_telemetry(
            db, envelope=envelope, topic=topic, txn_id=None, order_id=order.id if order else payload.get("order_id"),
            status="SHIPPED", error_detail=None,
        )
        txn = db.scalar(select(Transaction).where(Transaction.merchant_reference == mref))
        if txn:
            open_ship_incs = db.scalars(
                select(Incident).where(
                    Incident.transaction_id == txn.id,
                    Incident.incident_type == "FULFILMENT_FAILURE",
                    Incident.status.in_(UNRESOLVED_STATUSES),
                )
            ).all()
            for inc in open_ship_incs:
                inc.status = "RESOLVED"
                inc.resolved_at = utc_now()
                inc.updated_at = utc_now()
        return {"action": "SHIPMENT_RETRIED_PROJECTED", "merchant_reference": mref}

    return {"action": "IGNORED", "event_type": event_type}
