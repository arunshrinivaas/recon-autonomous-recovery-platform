import json
import uuid
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.api.auth import require_permission
from backend.app.api.dashboard import _enrich_transaction
from backend.app.database import get_db
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.repositories.transaction_repository import TransactionRepository
from backend.app.schemas.recovery import RecoveryOut, RecoveryPrecheckSummaryOut
from backend.app.schemas.transaction import (
    IncidentBrief,
    OrderSummary,
    ScanResponse,
    TransactionDetailOut,
    TransactionListOut,
    TransactionOut,
)
from backend.app.services.demo_showcase import derive_decision_recommendation
from backend.app.services.evidence_freshness import is_diagnosis_stale
from backend.app.services.outbox_service import OutboxService
from backend.app.services.reconciliation_engine import ReconciliationEngine
from backend.app.services.recovery_executor import RecoveryError, RecoveryExecutor
from backend.app.services.transaction_service import TransactionService

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


class IngestTransactionIn(BaseModel):
    provider_transaction_id: str
    merchant_reference: str
    amount: Decimal
    currency: str
    payment_status: str
    idempotency_key: str | None = None


class BatchIngestIn(BaseModel):
    transactions: list[IngestTransactionIn]


@router.post("", response_model=TransactionOut, status_code=201)
def ingest_transaction(
    payload: IngestTransactionIn,
    operator: dict = Depends(require_permission("transactions:write")),
    db: Session = Depends(get_db),
) -> TransactionOut:
    outbox = OutboxService(db)
    txn, event, _ = outbox.ingest_transaction(
        txn_id=f"txn_{uuid.uuid4().hex[:10]}",
        provider_transaction_id=payload.provider_transaction_id,
        merchant_reference=payload.merchant_reference,
        amount=payload.amount,
        currency=payload.currency,
        payment_status=payload.payment_status,
        idempotency_key=payload.idempotency_key,
    )
    if event and event.status == "PENDING":
        claimed = outbox.claim_pending_events(worker_id="api-ingest", limit=10)
        for ev in claimed:
            outbox.process_event(ev, orchestrator=orchestrator)
    return _enrich_transaction(db, txn)


@router.post("/batch")
def ingest_batch(
    payload: BatchIngestIn,
    operator: dict = Depends(require_permission("transactions:write")),
    db: Session = Depends(get_db),
) -> dict:
    outbox = OutboxService(db)
    ingested = 0
    for item in payload.transactions:
        _, _, is_new = outbox.ingest_transaction(
            txn_id=f"txn_{uuid.uuid4().hex[:10]}",
            provider_transaction_id=item.provider_transaction_id,
            merchant_reference=item.merchant_reference,
            amount=item.amount,
            currency=item.currency,
            payment_status=item.payment_status,
            idempotency_key=item.idempotency_key,
        )
        if is_new:
            ingested += 1
    processed = outbox.process_pending_batch(
        worker_id="api-batch", limit=len(payload.transactions) + 10, orchestrator=orchestrator
    )
    return {"ingested": ingested, "processed": processed}


@router.get("", response_model=TransactionListOut)
def list_transactions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    operator: dict = Depends(require_permission("transactions:read")),
    db: Session = Depends(get_db),
) -> TransactionListOut:
    repo = TransactionRepository(db)
    rows, total = repo.list_paginated(limit=limit, offset=offset)
    items = [_enrich_transaction(db, t) for t in rows]
    return TransactionListOut(items=items, total=total, limit=limit, offset=offset)


@router.get("/{transaction_id}")
def get_transaction(
    transaction_id: str,
    operator: dict = Depends(require_permission("transactions:read")),
    db: Session = Depends(get_db),
) -> dict:
    txn = TransactionRepository(db).get_by_id(transaction_id)
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found.")

    outcome = ReconciliationEngine(db).reconcile_transaction(txn)
    incidents = db.scalars(
        select(Incident)
        .where(Incident.transaction_id == txn.id)
        .order_by(Incident.detected_at.desc())
    ).all()
    base = _enrich_transaction(db, txn)

    primary_inc = incidents[0] if incidents else None
    rca = None
    agent_trace = []
    recoveries = []
    if primary_inc:
        if primary_inc.rca_json:
            rca = json.loads(primary_inc.rca_json)
        if primary_inc.agent_trace_json:
            agent_trace = json.loads(primary_inc.agent_trace_json)
        rec_rows = db.scalars(
            select(Recovery).where(Recovery.incident_id == primary_inc.id)
        ).all()
        executor = RecoveryExecutor(db)
        for r in rec_rows:
            rec_out = RecoveryOut.model_validate(r)
            try:
                rec_out.prechecks = RecoveryPrecheckSummaryOut.model_validate(
                    executor.evaluate_prechecks(r)
                )
            except RecoveryError:
                rec_out.prechecks = None
            recoveries.append(rec_out.model_dump(mode="json"))

    detail = TransactionDetailOut(
        **base.model_dump(),
        matched_orders=[
            OrderSummary.model_validate(o) for o in outcome.match.matched_orders
        ],
        incidents=[IncidentBrief.model_validate(i) for i in incidents],
        reconciliation_evidence=outcome.evidence,
    ).model_dump()
    detail["rca"] = rca
    detail["agent_trace"] = agent_trace
    detail["recoveries"] = recoveries
    if primary_inc:
        stale, stale_reason = is_diagnosis_stale(db, txn, primary_inc)
        detail["diagnosis_stale"] = stale
        detail["stale_reason"] = stale_reason if stale else None
        if rca is not None and not rca.get("decision_recommendation"):
            primary_rec = recoveries[0] if recoveries else {}
            rca["decision_recommendation"] = derive_decision_recommendation(
                incident_type=primary_inc.incident_type,
                payment_status=txn.payment_status,
                order_status=base.order_status,
                operation_type=str(primary_rec.get("operation_type") or ""),
                is_stale=stale,
                currency_mismatch=bool(
                    outcome.match.matched_orders
                    and outcome.match.matched_orders[0].currency != txn.currency
                ),
                missing_evidence=list(rca.get("missing_evidence") or []),
            )
            detail["rca"] = rca
    else:
        detail["diagnosis_stale"] = False
        detail["stale_reason"] = None
    return detail


@router.post("/scan", response_model=ScanResponse)
def scan_transactions(
    operator: dict = Depends(require_permission("transactions:write")),
    db: Session = Depends(get_db),
) -> ScanResponse:
    summary = TransactionService(db).scan_all_transactions()
    return ScanResponse(
        transactions_scanned=summary.transactions_scanned,
        discrepancies_found=summary.discrepancies_found,
        incidents_created=summary.incidents_created,
        incidents_existing=summary.incidents_existing,
    )
