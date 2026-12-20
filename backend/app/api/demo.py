"""API endpoints for controlled live AUREN -> RECON demonstration runs & reporting."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth import require_permission
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.services.demo_runner import demo_manager
from backend.app.services.demo_showcase import (
    get_showcase_status,
    reset_showcase_pack,
    seed_showcase_pack,
)

router = APIRouter(prefix="/api/demo", tags=["demo"])


class StartDemoRunIn(BaseModel):
    duration_minutes: int = Field(default=10, ge=1, le=15)
    target_transactions: int = Field(default=1500, ge=10, le=5000)
    incident_scenarios_target: int = Field(default=10, ge=1, le=25)


@router.post("/runs/start")
async def start_demo_run(
    payload: StartDemoRunIn,
    operator: dict = Depends(require_permission("synthetic:manage")),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Demo simulation is disabled in PRODUCTION.")
    try:
        state = demo_manager.start_run(
            duration_minutes=payload.duration_minutes,
            target_transactions=payload.target_transactions,
            incident_scenarios_target=payload.incident_scenarios_target,
            started_by=operator["email"],
        )
        return demo_manager.build_status_snapshot(state)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/stop")
async def stop_demo_run(
    run_id: str,
    operator: dict = Depends(require_permission("synthetic:manage")),
) -> dict:
    try:
        state = demo_manager.request_stop(run_id, emergency=False)
        return demo_manager.build_status_snapshot(state)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/runs/{run_id}/emergency-stop")
async def emergency_stop_demo_run(
    run_id: str,
    operator: dict = Depends(require_permission("synthetic:manage")),
) -> dict:
    try:
        state = demo_manager.request_stop(run_id, emergency=True)
        return demo_manager.build_status_snapshot(state)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/runs/current")
def get_current_demo_run(
    operator: dict = Depends(require_permission("system:read")),
) -> dict:
    state = demo_manager.get_current()
    if not state:
        return {"active": False, "run": None}
    return {"active": state.status in ("RUNNING", "STOPPING"), "run": demo_manager.build_status_snapshot(state)}


@router.get("/runs/{run_id}/report")
def get_demo_run_report(
    run_id: str,
    operator: dict = Depends(require_permission("system:read")),
) -> dict:
    state = demo_manager.get_run(run_id)
    if not state:
        raise HTTPException(status_code=404, detail="Demonstration run not found.")
    return demo_manager.build_report(state)


@router.get("/showcase/status")
def showcase_status(
    operator: dict = Depends(require_permission("system:read")),
    db: Session = Depends(get_db),
) -> dict:
    return get_showcase_status(db)


@router.post("/showcase/seed")
def seed_showcase(
    operator: dict = Depends(require_permission("synthetic:manage")),
    db: Session = Depends(get_db),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Demo showcase is disabled in PRODUCTION.")
    return seed_showcase_pack(db, triggered_by=operator["email"])


@router.post("/showcase/reset")
def reset_showcase(
    operator: dict = Depends(require_permission("synthetic:manage")),
    db: Session = Depends(get_db),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Demo showcase is disabled in PRODUCTION.")
    return reset_showcase_pack(db, triggered_by=operator["email"])
