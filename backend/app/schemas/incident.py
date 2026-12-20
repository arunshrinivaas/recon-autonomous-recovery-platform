from datetime import datetime
from pydantic import BaseModel, ConfigDict


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    transaction_id: str
    incident_type: str
    severity: str
    status: str
    description: str
    detected_at: datetime
    updated_at: datetime


class IncidentListOut(BaseModel):
    items: list[IncidentOut]
    total: int
    limit: int
    offset: int


class IncidentEvidenceOut(BaseModel):
    incident_id: str
    transaction_id: str
    incident_type: str
    severity: str
    status: str
    evidence: dict


class AuditLogItemOut(BaseModel):
    id: str
    incident_id: str
    actor: str
    actor_type: str  # HUMAN | SYSTEM
    action: str
    description: str
    details: dict
    created_at: datetime


class IncidentAuditOut(BaseModel):
    incident_id: str
    lifecycle_status: str
    items: list[AuditLogItemOut]
