import json
import uuid
from typing import Sequence
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.services.anomaly_detector import DetectedAnomaly
from backend.app.services.observability import log_operational_event, metrics
from backend.app.services.reconciliation_engine import ReconciliationEngine

UNRESOLVED_STATUSES = {"OPEN", "INVESTIGATING", "AWAITING_APPROVAL"}


class IncidentService:
    def __init__(self, db: Session):
        self.db = db

    def list_incidents(
        self, limit: int = 50, offset: int = 0, status: str | None = None
    ) -> Sequence[Incident]:
        stmt = select(Incident).order_by(Incident.detected_at.desc())
        if status:
            stmt = stmt.where(Incident.status == status)
        stmt = stmt.limit(limit).offset(offset)
        return self.db.scalars(stmt).all()

    def get_incident(self, incident_id: str) -> Incident | None:
        return self.db.get(Incident, incident_id)

    def create_or_get_unresolved(
        self,
        transaction_id: str,
        anomaly: DetectedAnomaly,
        evidence: dict,
    ) -> tuple[Incident, bool]:
        existing = self.db.scalar(
            select(Incident).where(
                Incident.transaction_id == transaction_id,
                Incident.incident_type == anomaly.incident_type,
                Incident.status.in_(UNRESOLVED_STATUSES),
            )
        )
        if existing:
            return existing, False

        incident = Incident(
            id=f"inc_{uuid.uuid4().hex[:12]}",
            transaction_id=transaction_id,
            incident_type=anomaly.incident_type,
            severity=anomaly.severity,
            status="OPEN",
            description=anomaly.description,
            evidence_json=json.dumps(evidence),
            detected_at=utc_now(),
            updated_at=utc_now(),
        )
        try:
            with self.db.begin_nested():
                self.db.add(incident)
                self.db.flush()
                audit = AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor="reconciliation_engine",
                    action="INCIDENT_DETECTED",
                    details_json=json.dumps(
                        {
                            "incident_type": anomaly.incident_type,
                            "severity": anomaly.severity,
                        }
                    ),
                    created_at=utc_now(),
                )
                self.db.add(audit)
            metrics.inc("recon_incidents_detected_total", labels={"status": anomaly.incident_type})
            log_operational_event(
                service="recon.incident_service",
                event="incident_detected",
                severity="WARNING",
                correlation_id=evidence.get("correlation_id") if isinstance(evidence, dict) else None,
                incident_id=incident.id,
                outcome=anomaly.incident_type,
            )
            return incident, True
        except IntegrityError:
            existing_after_race = self.db.scalar(
                select(Incident).where(
                    Incident.transaction_id == transaction_id,
                    Incident.incident_type == anomaly.incident_type,
                    Incident.status.in_(UNRESOLVED_STATUSES),
                )
            )
            if existing_after_race:
                return existing_after_race, False
            raise

    def investigate_incident(self, incident: Incident) -> Incident:
        """Re-runs deterministic reconciliation to refresh structured evidence."""
        try:
            existing_ev = json.loads(incident.evidence_json or "{}")
        except Exception:
            existing_ev = {}
        engine = ReconciliationEngine(self.db)
        outcome = engine.reconcile_transaction(incident.transaction)
        merged_ev = dict(outcome.evidence)
        for key in (
            "source_system",
            "auren_envelope",
            "contradictory_events",
            "requires_reconciliation",
            "trusted_payment_status",
        ):
            if key in existing_ev:
                merged_ev[key] = existing_ev[key]
        incident.evidence_json = json.dumps(merged_ev)
        if incident.incident_type == "PAYMENT_STATE_CONTRADICTION" or merged_ev.get("requires_reconciliation"):
            incident.status = "INVESTIGATING"
        else:
            incident.status = "INVESTIGATING" if outcome.anomalies else "RESOLVED"
        incident.updated_at = utc_now()

        audit = AuditLog(
            id=f"aud_{uuid.uuid4().hex[:12]}",
            incident_id=incident.id,
            actor="reconciliation_engine",
            action="INCIDENT_INVESTIGATED",
            details_json=json.dumps(
                {
                    "status": incident.status,
                    "anomaly_count": len(outcome.anomalies),
                }
            ),
            created_at=utc_now(),
        )
        self.db.add(audit)
        self.db.commit()
        self.db.refresh(incident)
        return incident
