"""Read-only investigation tools for the 5 specialist agents.

Write-capable recovery tools are strictly isolated in `services/recovery_executor.py`.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models.indian_commerce import RefundRecord
from backend.app.models.order import Order
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction


def inspect_application_logs(
    db: Session, transaction_id: str, incident_id: str | None = None, correlation_id: str | None = None
) -> list[dict]:
    """Read-only tool: fetch application logs correlated by transaction, incident, or correlation ID."""
    conditions = [ApplicationLog.transaction_id == transaction_id]
    if incident_id:
        conditions.append(ApplicationLog.incident_id == incident_id)
    if correlation_id:
        conditions.append(ApplicationLog.correlation_id == correlation_id)

    cond = conditions[0]
    for c in conditions[1:]:
        cond = cond | c

    rows = db.scalars(
        select(ApplicationLog).where(cond).order_by(ApplicationLog.timestamp.desc()).limit(20)
    ).all()
    return [
        {
            "id": r.id,
            "service_name": r.service_name,
            "level": r.level,
            "message": r.message,
            "correlation_id": r.correlation_id,
            "timestamp": r.timestamp.isoformat(),
        }
        for r in rows
    ]


def inspect_database_records(db: Session, transaction_id: str) -> dict:
    """Read-only tool: inspect payment transaction, matching orders, and refund records."""
    txn = db.get(Transaction, transaction_id)
    if not txn:
        return {"error": f"Transaction {transaction_id} not found"}

    orders = db.scalars(
        select(Order).where(
            (Order.provider_transaction_id == txn.provider_transaction_id)
            | (Order.merchant_reference == txn.merchant_reference)
        )
    ).all()
    refunds = db.scalars(
        select(RefundRecord).where(RefundRecord.transaction_id == txn.id)
    ).all()
    return {
        "transaction": {
            "id": txn.id,
            "provider_transaction_id": txn.provider_transaction_id,
            "merchant_reference": txn.merchant_reference,
            "correlation_id": txn.correlation_id,
            "amount": str(txn.amount),
            "currency": txn.currency,
            "payment_status": txn.payment_status,
            "response_time_ms": txn.response_time_ms,
        },
        "orders": [
            {
                "id": o.id,
                "merchant_reference": o.merchant_reference,
                "amount": str(o.amount),
                "currency": o.currency,
                "order_status": o.order_status,
            }
            for o in orders
        ],
        "refunds": [
            {
                "id": r.id,
                "refund_amount": str(r.refund_amount),
                "status": r.status,
                "reason": r.reason,
            }
            for r in refunds
        ],
    }


def inspect_kafka_events(
    db: Session, transaction_id: str, merchant_reference: str, correlation_id: str | None = None
) -> dict:
    """Read-only tool: inspect transaction-correlated Kafka events and consumer group lag."""
    cond = (KafkaEvent.transaction_id == transaction_id) | (
        KafkaEvent.correlation_id == merchant_reference
    )
    if correlation_id:
        cond = cond | (KafkaEvent.correlation_id == correlation_id)

    correlated = db.scalars(
        select(KafkaEvent).where(cond).order_by(KafkaEvent.timestamp.desc()).limit(20)
    ).all()
    return {
        "correlated_events": [
            {
                "event_id": r.event_id,
                "topic": r.topic,
                "consumer_group": r.consumer_group,
                "status": r.status,
                "lag_count": r.lag_count,
                "error_detail": r.error_detail,
                "timestamp": r.timestamp.isoformat(),
            }
            for r in correlated
        ],
    }


def inspect_recent_deployments(db: Session, limit: int = 10) -> list[dict]:
    """Read-only tool: inspect recent service deployments."""
    rows = db.scalars(
        select(DeploymentRecord).order_by(DeploymentRecord.deployed_at.desc()).limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "service_name": r.service_name,
            "version": r.version,
            "commit_sha": r.commit_sha,
            "status": r.status,
            "notes": r.notes,
            "deployed_at": r.deployed_at.isoformat(),
        }
        for r in rows
    ]


def retrieve_operational_knowledge(
    db: Session,
    *,
    query: str,
    incident_type: str | None = None,
    service_name: str | None = None,
    source_type: str | None = None,
    merchant_id: str | None = None,
    include_synthetic: bool = False,
    top_k: int = 5,
) -> dict:
    """Read-only ADK tool: retrieve verified historical incidents and active runbooks via hybrid RAG."""
    from backend.app.services.rag.retrieval_service import (
        RagRetrievalService,
        RetrievalFilters,
    )

    try:
        svc = RagRetrievalService(db)
        resp = svc.retrieve_operational_knowledge(
            query=query,
            filters=RetrievalFilters(
                source_type=source_type,
                incident_type=incident_type,
                service_name=service_name,
                merchant_id=merchant_id,
                include_synthetic=include_synthetic,
            ),
            top_k=top_k,
        )
        items = [
            {
                "chunk_id": r.chunk_id,
                "document_id": r.document_id,
                "title": r.title,
                "source_type": r.source_type,
                "source_id": r.source_id,
                "section_heading": r.section_heading,
                "heading_path": r.heading_path,
                "excerpt": r.content[:360],
                "source_version": r.source_version,
                "source_reference": r.source_reference,
                "citation_reference": f"{r.source_reference}#{r.chunk_id} ({r.source_version})",
                "retrieval_method": r.retrieval_method,
                "rrf_score": r.rrf_score,
                "semantic_rank": r.semantic_rank,
                "keyword_rank": r.keyword_rank,
            }
            for r in resp.results
        ]
        return {
            "retrieval_mode": resp.retrieval_mode,
            "latency_ms": resp.latency_ms,
            "embedding_available": resp.embedding_available,
            "semantic_count": resp.semantic_count,
            "keyword_count": resp.keyword_count,
            "results": items,
            "historical_incidents": [i for i in items if i["source_type"] == "HISTORICAL_INCIDENT"],
            "runbook_references": [i for i in items if i["source_type"] == "RUNBOOK"],
            "error": resp.error,
        }
    except Exception as exc:
        return {
            "retrieval_mode": "UNAVAILABLE",
            "latency_ms": 0.0,
            "embedding_available": False,
            "semantic_count": 0,
            "keyword_count": 0,
            "results": [],
            "historical_incidents": [],
            "runbook_references": [],
            "error": f"Retrieval unavailable: {type(exc).__name__}",
        }
