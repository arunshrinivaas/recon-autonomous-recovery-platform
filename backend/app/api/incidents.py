import json
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.api.auth import require_permission
from backend.app.database import get_db
from backend.app.models.incident import Incident
from backend.app.schemas.incident import (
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
