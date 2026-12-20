import json
import os
from datetime import timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.app.api.auth import rate_limit, require_permission
from backend.app.config import settings
from backend.app.database import get_db, utc_now
from backend.app.models.consumer_idempotency import (
    KafkaDlqEvent,
    NotificationRecord,
    OperationalAnalytic,
)
from backend.app.models.incident import Incident
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.models.worker_heartbeat import WorkerHeartbeat
from backend.app.seed.demo_data import reset_all_data, run_reproducible_demo_scenario
from backend.app.services.kafka_consumer import (
    EnvelopeValidationError,
    kafka_consumer_manager,
)
from backend.app.services.kafka_publisher import kafka_publisher
from backend.app.services.model_gateway import model_gateway
from backend.app.services.monitoring_worker import monitor_worker

router = APIRouter(tags=["system"])


@router.get("/api/system/health")
async def get_system_health(
    operator: dict = Depends(require_permission("system:read")),
    db: Session = Depends(get_db),
) -> dict:
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    outbox_pending = (
        db.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.status == "PENDING")
        )
        or 0
    )
    outbox_processed = (
        db.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.status.in_(["PROCESSED", "PUBLISHED"]))
        )
        or 0
    )
    outbox_failed = (
        db.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.status == "FAILED")
        )
        or 0
    )
    kafka_lag = (
        db.scalar(
            select(func.coalesce(func.sum(KafkaEvent.lag_count), 0))
        )
        or 0
    )
    kafka_failed = (
        db.scalar(
            select(func.count())
            .select_from(KafkaEvent)
            .where(KafkaEvent.status.in_(["FAILED", "LAGGING"]))
        )
        or 0
    )
    deployments = db.scalars(
        select(DeploymentRecord).order_by(DeploymentRecord.deployed_at.desc()).limit(5)
    ).all()

    is_kafka_mode = settings.event_bus_mode == "kafka"
    is_api_only = (settings.runtime_role or "").strip().lower() == "api"
    ai_health = model_gateway.get_provider_health()
    if ai_health.get("last_investigation_mode") is None:
        latest_rca_json = db.scalar(
            select(Incident.rca_json)
            .where(Incident.rca_json.is_not(None))
            .order_by(Incident.updated_at.desc())
            .limit(1)
        )
        if latest_rca_json:
            try:
                parsed_rca = json.loads(latest_rca_json)
                if parsed_rca.get("analysis_mode"):
                    ai_health["last_investigation_mode"] = parsed_rca["analysis_mode"]
            except Exception:
                pass

    if is_api_only:
        hb = db.scalar(
            select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_heartbeat_at.desc()).limit(1)
        )
        if not hb:
            worker_status = "STOPPED"
            consumer_health = []
            kafka_connected = False
            kafka_health = "UNHEALTHY" if is_kafka_mode else "HEALTHY"
            last_cycle_at = None
        else:
            hb_dt = hb.last_heartbeat_at
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=timezone.utc)
            age_s = (utc_now() - hb_dt).total_seconds()
            try:
                consumer_health = json.loads(hb.consumers_json or "[]")
            except Exception:
                consumer_health = []
            last_cycle_at = hb.last_cycle_at.isoformat() if hb.last_cycle_at else None
            if hb.status == "STOPPED":
                worker_status = "STOPPED"
                kafka_connected = False
                kafka_health = "UNHEALTHY" if is_kafka_mode else "HEALTHY"
            elif age_s > 20.0:
                worker_status = "STALE"
                kafka_connected = False
                kafka_health = "DEGRADED" if is_kafka_mode else "DEGRADED"
            else:
                worker_status = hb.status
                kafka_connected = bool(hb.kafka_connected)
                if is_kafka_mode:
                    kafka_health = (
                        "HEALTHY"
                        if (kafka_connected and hb.kafka_groups_total > 0 and hb.kafka_groups_healthy == hb.kafka_groups_total)
                        else ("STARTING" if hb.status == "STARTING" else "DEGRADED")
                    )
                else:
                    kafka_health = "DEGRADED" if kafka_failed > 0 or kafka_lag > 0 else "HEALTHY"
    else:
        consumer_health = await kafka_consumer_manager.get_health_async() if is_kafka_mode else []
        kafka_connected = kafka_publisher.kafka_connected if is_kafka_mode else False
        worker_status = monitor_worker.status if not is_kafka_mode else kafka_publisher.status
        last_cycle_at = monitor_worker.last_cycle_at
        kafka_health = (
            ("HEALTHY" if kafka_connected else "UNHEALTHY")
            if is_kafka_mode
            else ("DEGRADED" if kafka_failed > 0 or kafka_lag > 0 else "HEALTHY")
        )

    ai_degraded = bool(ai_health.get("routing_enabled")) and not bool(ai_health.get("provider_available"))
    overall_health = (
        "UNHEALTHY"
        if (not db_ok or (is_kafka_mode and not kafka_connected and worker_status != "STARTING"))
        else ("DEGRADED" if (ai_degraded or kafka_health == "DEGRADED" or worker_status in ("STALE", "DEGRADED")) else "HEALTHY")
    )
    recent_errors = [
        {"component": "kafka_outbox", "count": int(outbox_failed), "category": "PUBLISH_FAILED"}
        for _ in [1]
        if outbox_failed > 0
    ]
    if ai_health.get("last_failure_category"):
        recent_errors.append(
            {
                "component": f"llm:{ai_health['active_provider']}",
                "count": 1,
                "category": ai_health["last_failure_category"],
            }
        )
    return {
        "environment": settings.environment,
        "overall_health": overall_health,
        "database_health": "HEALTHY" if db_ok else "UNHEALTHY",
        "database_mode": settings.database_mode.upper(),
        "event_bus_mode": settings.event_bus_mode,
        "mcp_mode": settings.mcp_mode,
        "kafka_connected": kafka_connected if is_kafka_mode else False,
        "publisher_status": (worker_status if is_api_only else kafka_publisher.status) if is_kafka_mode else "SIMULATED",
        "last_successful_publish_at": kafka_publisher.last_successful_publish_at if (is_kafka_mode and not is_api_only) else last_cycle_at,
        "pending_outbox_count": int(outbox_pending),
        "failed_publish_count": int(outbox_failed) if is_kafka_mode else 0,
        "kafka_health": kafka_health,
        "kafka_mode": "APACHE_KAFKA" if is_kafka_mode else "SIMULATED_SQLITE",
        "consumers": consumer_health,
        "ai_mode": ai_health["ai_mode"],
        "ai_health": ai_health,
        "worker_status": worker_status,
        "last_cycle_at": last_cycle_at,
        "kafka_lag_total": int(kafka_lag),
        "kafka_failed_events": int(kafka_failed),
        "outbox_pending": int(outbox_pending),
        "outbox_processed": int(outbox_processed),
        "model_gateway_circuit": ai_health["circuit_state"],
        "recent_errors": recent_errors,
        "recent_deployments": [
            {
                "id": d.id,
                "service_name": d.service_name,
                "version": d.version,
                "commit_sha": d.commit_sha,
                "status": d.status,
                "notes": d.notes,
                "deployed_at": d.deployed_at.isoformat(),
            }
            for d in deployments
        ],
    }


@router.post("/api/demo/scenario")
def trigger_demo_scenario(
    operator: dict = Depends(require_permission("system:admin")),
    db: Session = Depends(get_db),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Demo scenario endpoints are disabled in PRODUCTION.")
    return run_reproducible_demo_scenario(db, total_transactions=500)


@router.post("/api/demo/reset")
def reset_demo(
    operator: dict = Depends(require_permission("system:admin")),
    db: Session = Depends(get_db),
) -> dict:
    if settings.environment == "PRODUCTION":
        raise HTTPException(status_code=403, detail="Demo reset endpoints are disabled in PRODUCTION.")
    reset_all_data(db)
    return {"status": "reset"}


@router.get("/api/system/dlq")
def list_dlq_events(
    limit: int = Query(default=50, ge=1, le=200),
    consumer_group: str | None = Query(default=None),
    operator: dict = Depends(require_permission("dlq:read")),
    db: Session = Depends(get_db),
) -> list[dict]:
    stmt = select(KafkaDlqEvent).order_by(KafkaDlqEvent.failed_at.desc()).limit(limit)
    if consumer_group:
        stmt = (
            select(KafkaDlqEvent)
            .where(KafkaDlqEvent.consumer_group == consumer_group)
            .order_by(KafkaDlqEvent.failed_at.desc())
            .limit(limit)
        )
    rows = db.scalars(stmt).all()
    return [
        {
            "id": r.id,
            "event_id": r.event_id,
            "consumer_group": r.consumer_group,
            "original_topic": r.original_topic,
            "original_partition": r.original_partition,
            "original_offset": r.original_offset,
            "failure_reason": r.failure_reason,
            "retry_count": r.retry_count,
            "status": r.status,
            "failed_at": r.failed_at.isoformat(),
            "replay_count": r.replay_count,
            "last_replayed_at": r.last_replayed_at.isoformat() if r.last_replayed_at else None,
            "last_replayed_by": r.last_replayed_by,
            "last_replay_result": r.last_replay_result,
        }
        for r in rows
    ]


@router.post(
    "/api/system/dlq/{dlq_id}/replay",
    dependencies=[Depends(rate_limit("dlq_replay", 20))],
)
def replay_dlq_event(
    dlq_id: str,
    operator: dict = Depends(require_permission("dlq:replay")),
    db: Session = Depends(get_db),
) -> dict:
    row = db.get(KafkaDlqEvent, dlq_id)
    if not row:
        raise HTTPException(status_code=404, detail="DLQ event record not found.")

    consumer = kafka_consumer_manager.get_consumer(row.consumer_group)
    if not consumer:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown consumer_group '{row.consumer_group}' for DLQ replay.",
        )

    try:
        result = consumer.replay_dlq_envelope(
            {
                "raw_payload": row.raw_payload,
                "original_topic": row.original_topic,
                "original_partition": row.original_partition,
                "original_offset": row.original_offset,
            }
        )
    except EnvelopeValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DLQ replay failed: {exc}") from exc

    row.replay_count += 1
    row.last_replayed_at = utc_now()
    row.last_replayed_by = operator["email"]
    row.last_replay_result = result
    row.status = "REPLAYED" if result == "COMPLETED" else "SKIPPED_DUPLICATE"
    db.commit()
    db.refresh(row)

    return {
        "id": row.id,
        "event_id": row.event_id,
        "consumer_group": row.consumer_group,
        "status": row.status,
        "replay_count": row.replay_count,
        "last_replayed_at": row.last_replayed_at.isoformat() if row.last_replayed_at else None,
        "last_replayed_by": row.last_replayed_by,
        "last_replay_result": row.last_replay_result,
    }


@router.get("/api/system/analytics")
def get_operational_analytics(
    operator: dict = Depends(require_permission("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    counters = {
        r.metric_key: r.metric_value
        for r in db.scalars(select(OperationalAnalytic)).all()
    }
    txn_total = db.scalar(select(func.count()).select_from(Transaction)) or 0
    inc_rows = db.execute(
        select(Incident.incident_type, Incident.severity, Incident.status, func.count())
        .group_by(Incident.incident_type, Incident.severity, Incident.status)
    ).all()
    by_type: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for itype, sev, st, cnt in inc_rows:
        by_type[itype] = by_type.get(itype, 0) + cnt
        by_severity[sev] = by_severity.get(sev, 0) + cnt
        by_status[st] = by_status.get(st, 0) + cnt

    rec_total = db.scalar(select(func.count()).select_from(Recovery)) or 0
    rec_approved = (
        db.scalar(
            select(func.count()).select_from(Recovery).where(Recovery.approval_status == "APPROVED")
        )
        or 0
    )
    rec_rejected = (
        db.scalar(
            select(func.count()).select_from(Recovery).where(Recovery.approval_status == "REJECTED")
        )
        or 0
    )
    rec_verified = (
        db.scalar(
            select(func.count()).select_from(Recovery).where(Recovery.verification_status == "VERIFIED")
        )
        or 0
    )
    rec_verif_failed = (
        db.scalar(
            select(func.count()).select_from(Recovery).where(Recovery.verification_status == "FAILED")
        )
        or 0
    )
    dlq_total = db.scalar(select(func.count()).select_from(KafkaDlqEvent)) or 0

    return {
        "consumer_counters": counters,
        "transactions_total": int(txn_total),
        "incidents_by_type": by_type,
        "incidents_by_severity": by_severity,
        "incidents_by_status": by_status,
        "recoveries_total": int(rec_total),
        "recoveries_approved": int(rec_approved),
        "recoveries_rejected": int(rec_rejected),
        "recoveries_verified": int(rec_verified),
        "recoveries_verification_failed": int(rec_verif_failed),
        "dlq_events_total": int(dlq_total),
    }


@router.get("/api/system/notifications")
def list_operational_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    operator: dict = Depends(require_permission("notifications:read")),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.scalars(
        select(NotificationRecord).order_by(NotificationRecord.created_at.desc()).limit(limit)
    ).all()
    return {
        "delivery_mode": "INTERNAL_RECORDED_ONLY",
        "external_delivery_enabled": False,
        "items": [
            {
                "id": r.id,
                "event_id": r.event_id,
                "notification_type": r.notification_type,
                "target_entity_id": r.target_entity_id,
                "message": r.message,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }
