import json
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.api.auth import require_permission
from backend.app.database import get_db
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.schemas.incident import (
    AuditLogItemOut,
    IncidentAuditOut,
    IncidentEvidenceOut,
    IncidentListOut,
    IncidentOut,
)
from backend.app.services.incident_service import IncidentService

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


@router.get("", response_model=IncidentListOut)
def list_incidents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    operator: dict = Depends(require_permission("incidents:read")),
    db: Session = Depends(get_db),
) -> IncidentListOut:
    count_stmt = select(func.count()).select_from(Incident)
    if status:
        count_stmt = count_stmt.where(Incident.status == status)
    total = db.scalar(count_stmt) or 0

    rows = IncidentService(db).list_incidents(limit=limit, offset=offset, status=status)
    return IncidentListOut(
        items=[IncidentOut.model_validate(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{incident_id}", response_model=IncidentOut)
def get_incident(
    incident_id: str,
    operator: dict = Depends(require_permission("incidents:read")),
    db: Session = Depends(get_db),
) -> IncidentOut:
    incident = IncidentService(db).get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return IncidentOut.model_validate(incident)


@router.post("/{incident_id}/investigate", response_model=IncidentOut)
def investigate_incident(
    incident_id: str,
    operator: dict = Depends(require_permission("incidents:investigate")),
    db: Session = Depends(get_db),
) -> IncidentOut:
    incident = IncidentService(db).get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found.")
    orchestrator.investigate(db, incident)
    return IncidentOut.model_validate(incident)


@router.get("/{incident_id}/evidence", response_model=IncidentEvidenceOut)
def get_incident_evidence(
    incident_id: str,
    operator: dict = Depends(require_permission("incidents:read")),
    db: Session = Depends(get_db),
) -> IncidentEvidenceOut:
    incident = IncidentService(db).get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found.")
    try:
        evidence = json.loads(incident.evidence_json)
    except json.JSONDecodeError:
        evidence = {}

    return IncidentEvidenceOut(
        incident_id=incident.id,
        transaction_id=incident.transaction_id,
        incident_type=incident.incident_type,
        severity=incident.severity,
        status=incident.status,
        evidence=evidence,
    )


_AUDIT_DESCRIPTIONS = {
    "INCIDENT_DETECTED": "Anomaly detected and incident created",
    "INCIDENT_INVESTIGATED": "Deterministic reconciliation refreshed",
    "INVESTIGATION_STARTED": "Autonomous investigation started",
    "INVESTIGATION_FAILED": "Autonomous investigation failed; incident returned to OPEN",
    "DIAGNOSIS_MARKED_STALE_AND_REFRESHED": "Diagnosis marked stale on new evidence and re-investigated",
    "RECOVERY_APPROVAL_INVALIDATED_EVIDENCE_CHANGED": "Prior approval invalidated because underlying evidence changed",
    "MULTI_AGENT_INVESTIGATION_COMPLETED": "Multi-agent investigation and RCA completed",
    "RECOVERY_APPROVED": "Operator authorized recovery execution",
    "RECOVERY_REJECTED": "Operator rejected recovery plan",
    "RECOVERY_EXECUTED": "Recovery operation executed",
    "RECOVERY_EXECUTION_UNCERTAIN": "Recovery execution timed out; awaiting external confirmation",
    "RECOVERY_BLOCKED_MANUAL_INTERVENTION": "Recovery blocked pending manual intervention",
    "RECOVERY_EXECUTION_FAILED": "Recovery execution failed",
    "INDEPENDENT_VERIFICATION": "Independent post-execution verification recorded",
    "INDEPENDENT_VERIFICATION_DEFERRED": "Independent verification deferred (target unavailable)",
}


def _sanitize_audit_details(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    blocked_keys = {"password", "token", "secret", "api_key", "authorization", "cookie"}
    return {
        k: v
        for k, v in parsed.items()
        if str(k).lower() not in blocked_keys
    }


@router.get("/{incident_id}/audit", response_model=IncidentAuditOut)
def get_incident_audit(
    incident_id: str,
    operator: dict = Depends(require_permission("incidents:read")),
    db: Session = Depends(get_db),
) -> IncidentAuditOut:
    incident = IncidentService(db).get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found.")

    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.incident_id == incident_id)
        .order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
    ).all()

    items = [
        AuditLogItemOut(
            id=row.id,
            incident_id=row.incident_id,
            actor=row.actor,
            actor_type="HUMAN" if "@" in (row.actor or "") else "SYSTEM",
            action=row.action,
            description=_AUDIT_DESCRIPTIONS.get(
                row.action, row.action.replace("_", " ").title()
            ),
            details=_sanitize_audit_details(row.details_json),
            created_at=row.created_at,
        )
        for row in rows
    ]
    return IncidentAuditOut(
        incident_id=incident.id,
        lifecycle_status=incident.status,
        items=items,
    )
