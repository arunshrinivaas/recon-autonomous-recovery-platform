import asyncio
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database
from backend.app.api.auth import require_permission
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.indian_commerce import ScenarioGroundTruth
from backend.app.synthetic.constants import PROFILES
from backend.app.synthetic.generator import (
    ACTIVE_JOBS,
    GenerationJobState,
    SyntheticDataEngine,
    reset_synthetic_database,
)
from backend.app.synthetic.scenarios import SCENARIO_CATALOG

router = APIRouter(prefix="/api/synthetic", tags=["synthetic"])


class GenerateSyntheticIn(BaseModel):
    profile: str = "DEVELOPMENT"
    seed: int = 20261218
    total_transactions: int | None = None
    scenario_count: int | None = None


def _run_generation_thread(job: GenerationJobState, req: GenerateSyntheticIn) -> None:
    try:
        with database.SessionLocal() as db:
            SyntheticDataEngine(db, seed=req.seed).generate(
                profile=req.profile,
                total_transactions=req.total_transactions,
                scenario_count=req.scenario_count,
                job_state=job,
            )
    except Exception as exc:
        job.status = "FAILED"
        job.error = str(exc)


@router.post("/generate")
async def generate_synthetic(
    payload: GenerateSyntheticIn,
    operator: dict = Depends(require_permission("synthetic:manage")),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Synthetic generation is disabled in PRODUCTION.")
    profile_upper = payload.profile.upper()
    if profile_upper not in PROFILES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid profile '{payload.profile}'. Must be DEVELOPMENT, DEMONSTRATION, or STRESS.",
        )
    target = (
        payload.total_transactions
        if payload.total_transactions is not None
        else PROFILES[profile_upper]["transactions"]
    )
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    job = GenerationJobState(
        job_id=job_id,
        profile=profile_upper,
        seed=payload.seed,
        total_target=target,
    )
    ACTIVE_JOBS[job_id] = job
    asyncio.create_task(asyncio.to_thread(_run_generation_thread, job, payload))
    return {
        "job_id": job_id,
        "profile": profile_upper,
        "total_target": target,
        "status": "RUNNING",
        "data_origin": "SYNTHETIC",
    }


@router.get("/status/{job_id}")
def get_generation_status(
    job_id: str,
    operator: dict = Depends(require_permission("synthetic:manage")),
) -> dict:
    job = ACTIVE_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Generation job not found.")
    return {
        "job_id": job.job_id,
        "profile": job.profile,
        "seed": job.seed,
        "total_target": job.total_target,
        "inserted": job.inserted,
        "scenarios_injected": job.scenarios_injected,
        "incidents_created": job.incidents_created,
        "status": job.status,
        "elapsed_seconds": job.elapsed_seconds,
        "throughput_tps": job.throughput_tps,
        "error": job.error,
    }


@router.post("/reset")
def reset_synthetic(
    operator: dict = Depends(require_permission("synthetic:manage")),
    db: Session = Depends(get_db),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Synthetic reset is disabled in PRODUCTION.")
    reset_synthetic_database(db)
    return {"status": "reset", "data_origin": "SYNTHETIC"}


@router.get("/scenarios")
def list_scenarios(
    operator: dict = Depends(require_permission("synthetic:manage")),
    db: Session = Depends(get_db),
) -> dict:
    injected = db.scalars(select(ScenarioGroundTruth)).all()
    return {
        "catalog_count": len(SCENARIO_CATALOG),
        "catalog": SCENARIO_CATALOG,
        "injected_count": len(injected),
        "data_origin": "SYNTHETIC",
    }
