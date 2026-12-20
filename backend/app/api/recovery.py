from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.auth import rate_limit, require_permission
from backend.app.database import get_db
from backend.app.models.recovery import Recovery
from backend.app.schemas.recovery import RecoveryOut, RecoveryPrecheckSummaryOut
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor

router = APIRouter(prefix="/api/recoveries", tags=["recoveries"])


class RejectBody(BaseModel):
    reason: str


class VerifyBody(BaseModel):
    external_confirmed: bool = False


def _to_recovery_out(r: Recovery, db: Session | None = None) -> RecoveryOut:
    out = RecoveryOut.model_validate(r)
    if r.incident:
        out.transaction_id = r.incident.transaction_id
        if r.incident.transaction:
            out.merchant_reference = r.incident.transaction.merchant_reference
    if db is not None:
        try:
            prechecks = RecoveryExecutor(db).evaluate_prechecks(r)
            out.prechecks = RecoveryPrecheckSummaryOut.model_validate(prechecks)
        except RecoveryError:
            out.prechecks = None
    return out


@router.get("", response_model=list[RecoveryOut])
def list_recoveries(
    operator: dict = Depends(require_permission("recovery:read")),
    db: Session = Depends(get_db),
) -> list[RecoveryOut]:
    rows = db.scalars(select(Recovery).order_by(Recovery.created_at.desc())).all()
    return [_to_recovery_out(r, db) for r in rows]


@router.get("/{recovery_id}/prechecks", response_model=RecoveryPrecheckSummaryOut)
def get_recovery_prechecks(
    recovery_id: str,
    operator: dict = Depends(require_permission("recovery:read")),
    db: Session = Depends(get_db),
) -> RecoveryPrecheckSummaryOut:
    rec = db.get(Recovery, recovery_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recovery record not found.")
    try:
        summary = RecoveryExecutor(db).evaluate_prechecks(rec)
        return RecoveryPrecheckSummaryOut.model_validate(summary)
    except RecoveryError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err


@router.post(
    "/{recovery_id}/approve",
    response_model=RecoveryOut,
    dependencies=[Depends(rate_limit("recovery_approve", 30))],
)
def approve_recovery(
    recovery_id: str,
    operator: dict = Depends(require_permission("recovery:approve")),
    db: Session = Depends(get_db),
) -> RecoveryOut:
    rec = db.get(Recovery, recovery_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recovery record not found.")
    try:
        updated = RecoveryExecutor(db).approve(
            rec, approver_identity=operator["email"]
        )
        return RecoveryOut.model_validate(updated)
    except RecoveryError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err


@router.post(
    "/{recovery_id}/reject",
    response_model=RecoveryOut,
    dependencies=[Depends(rate_limit("recovery_reject", 30))],
)
def reject_recovery(
    recovery_id: str,
    body: RejectBody,
    operator: dict = Depends(require_permission("recovery:reject")),
    db: Session = Depends(get_db),
) -> RecoveryOut:
    rec = db.get(Recovery, recovery_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recovery record not found.")
    try:
        updated = RecoveryExecutor(db).reject(
            rec, approver_identity=operator["email"], reason=body.reason
        )
        return RecoveryOut.model_validate(updated)
    except RecoveryError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err


@router.post(
    "/{recovery_id}/execute",
    response_model=RecoveryOut,
    dependencies=[Depends(rate_limit("recovery_execute", 30))],
)
def execute_recovery(
    recovery_id: str,
    operator: dict = Depends(require_permission("recovery:execute")),
    db: Session = Depends(get_db),
) -> RecoveryOut:
    rec = db.get(Recovery, recovery_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recovery record not found.")
    try:
        updated = RecoveryExecutor(db).execute(rec, actor=operator["email"])
        return RecoveryOut.model_validate(updated)
    except RecoveryError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err


@router.post("/{recovery_id}/verify", response_model=RecoveryOut)
def verify_recovery(
    recovery_id: str,
    body: VerifyBody,
    operator: dict = Depends(require_permission("recovery:execute")),
    db: Session = Depends(get_db),
) -> RecoveryOut:
    rec = db.get(Recovery, recovery_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recovery record not found.")
    try:
        updated = RecoveryExecutor(db).verify(
            rec, actor=operator["email"], external_confirmed=body.external_confirmed
        )
        return RecoveryOut.model_validate(updated)
    except RecoveryError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err
