from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.recovery import _to_recovery_out
from backend.app.config import settings
from backend.app.api.auth import require_permission
from backend.app.database import get_db
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.synthetic.generator import CURRENT_SYNTHETIC_PROFILE
from backend.app.repositories.order_repository import OrderRepository
from backend.app.schemas.recovery import (
    DashboardMetricsOut,
    DashboardSummaryOut,
    RecoveryOut,
)
from backend.app.schemas.transaction import TransactionOut

router = APIRouter(tags=["dashboard"])


def _enrich_transaction(db: Session, txn: Transaction) -> TransactionOut:
    orders = OrderRepository(db).find_matching_orders(
        provider_transaction_id=txn.provider_transaction_id,
        merchant_reference=txn.merchant_reference,
        idempotency_key=txn.idempotency_key,
    )
    open_incident = db.scalar(
        select(Incident)
        .where(Incident.transaction_id == txn.id)
        .order_by(Incident.detected_at.desc())
    )
    return TransactionOut(
        id=txn.id,
        provider_transaction_id=txn.provider_transaction_id,
        merchant_reference=txn.merchant_reference,
        idempotency_key=txn.idempotency_key,
        amount=txn.amount,
        currency=txn.currency,
        payment_status=txn.payment_status,
        order_status=orders[0].order_status if orders else "MISSING",
        issue_type=open_incident.incident_type if open_incident else "None",
        incident_status=open_incident.status if open_incident else "RECONCILED",
        data_origin=txn.data_origin,
        created_at=txn.created_at,
        updated_at=txn.updated_at,
    )


@router.get("/api/dashboard/summary", response_model=DashboardSummaryOut)
def get_dashboard_summary(
    operator: dict = Depends(require_permission("transactions:read")),
    db: Session = Depends(get_db),
) -> DashboardSummaryOut:
    monitored = db.scalar(select(func.count()).select_from(Transaction)) or 0
    open_incidents = db.scalars(
        select(Incident).where(
            Incident.status.in_(["OPEN", "INVESTIGATING", "AWAITING_APPROVAL"])
        )
    ).all()

    attention_txn_ids = list({inc.transaction_id for inc in open_incidents})
    attention_txns: list[TransactionOut] = []
    if attention_txn_ids:
        txns = db.scalars(
            select(Transaction)
            .where(Transaction.id.in_(attention_txn_ids))
            .order_by(Transaction.created_at.desc())
        ).all()
        attention_txns = [_enrich_transaction(db, t) for t in txns]

    awaiting_approval = (
        db.scalar(
            select(func.count())
            .select_from(Recovery)
            .where(Recovery.approval_status == "PENDING")
        )
        or 0
    )
    recovered_count = (
        db.scalar(
            select(func.count())
            .select_from(Recovery)
            .where(Recovery.execution_status == "COMPLETED")
        )
        or 0
    )
    recent_recoveries = db.scalars(
        select(Recovery).order_by(Recovery.updated_at.desc()).limit(5)
    ).all()

    total_incidents = db.scalar(select(func.count()).select_from(Incident)) or 0
    investigations_completed = (
        db.scalar(
            select(func.count())
            .select_from(Incident)
            .where(Incident.rca_json.is_not(None))
        )
        or 0
    )
    verified_recoveries = (
        db.scalar(
            select(func.count())
            .select_from(Recovery)
            .where(Recovery.verification_status == "VERIFIED")
        )
        or 0
    )
    severity_rows = db.execute(
        select(Incident.severity, func.count()).group_by(Incident.severity)
    ).all()
    severity_dist = {str(sev): int(cnt) for sev, cnt in severity_rows}
    healthy = max(0, monitored - len(attention_txns))

    return DashboardSummaryOut(
        environment=settings.environment,
        metrics=DashboardMetricsOut(
            transactions_monitored=monitored,
            transactions_requiring_attention=len(attention_txns),
            recoveries_awaiting_approval=awaiting_approval,
            successfully_recovered_transactions=recovered_count,
            healthy_transactions=healthy,
            detected_anomalies=total_incidents,
            open_incidents=len(open_incidents),
            investigations_completed=investigations_completed,
            executed_recoveries=recovered_count,
            verified_recoveries=verified_recoveries,
            severity_distribution=severity_dist,
            synthetic_profile=dict(CURRENT_SYNTHETIC_PROFILE),
        ),
        requires_attention=attention_txns,
        recent_activity=[_to_recovery_out(r) for r in recent_recoveries],
    )
