"""recon-ops-mcp: Strictly read-only STDIO MCP server for operational investigation."""

from mcp.server.fastmcp import FastMCP
from sqlalchemy import func, select

from backend.app.agents.tools import (
    inspect_application_logs,
    inspect_database_records,
    inspect_kafka_events,
    inspect_recent_deployments as _inspect_recent_deployments,
)
from backend.app.config import settings
from backend.app.mcp.common import (
    clamp_limit,
    clean_id,
    readonly_db_session,
    structured_error,
)
from backend.app.models.outbox import OutboxEvent
from backend.app.models.telemetry import KafkaEvent
from backend.app.services.incident_service import IncidentService

mcp = FastMCP("recon-ops-mcp")


@mcp.tool()
def inspect_incident(incident_id: str, correlation_id: str = "") -> dict:
    """Read-only: inspect incident classification, severity, status, and description."""
    try:
        inc_id = clean_id(incident_id, field_name="incident_id", max_len=64)
        with readonly_db_session() as db:
            inc = IncidentService(db).get_incident(inc_id)
            if not inc:
                return structured_error("inspect_incident", f"Incident '{inc_id}' not found.", correlation_id)
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "incident": {
                    "id": inc.id,
                    "transaction_id": inc.transaction_id,
                    "incident_type": inc.incident_type,
                    "severity": inc.severity,
                    "status": inc.status,
                    "description": inc.description,
                    "detected_at": inc.detected_at.isoformat(),
                    "updated_at": inc.updated_at.isoformat(),
                },
            }
    except Exception as exc:
        return structured_error("inspect_incident", exc, correlation_id)


@mcp.tool()
def search_application_logs(
    transaction_id: str,
    incident_id: str = "",
    correlation_id: str = "",
    limit: int = 20,
) -> dict:
    """Read-only: fetch bounded application logs correlated by transaction, incident, or correlation ID."""
    try:
        txn_id = clean_id(transaction_id, field_name="transaction_id", max_len=64)
        bounded = clamp_limit(limit, default=20, max_limit=20)
        with readonly_db_session() as db:
            logs = inspect_application_logs(
                db,
                txn_id,
                incident_id.strip() or None,
                correlation_id.strip() or None,
            )[:bounded]
            return {"ok": True, "correlation_id": correlation_id, "logs": logs, "count": len(logs)}
    except Exception as exc:
        return structured_error("search_application_logs", exc, correlation_id)


@mcp.tool()
def inspect_database_consistency(transaction_id: str, correlation_id: str = "") -> dict:
    """Read-only: inspect transaction, matched orders, and refund parity records."""
    try:
        txn_id = clean_id(transaction_id, field_name="transaction_id", max_len=64)
        with readonly_db_session() as db:
            data = inspect_database_records(db, txn_id)
            if "error" in data:
                return structured_error("inspect_database_consistency", data["error"], correlation_id)
            return {"ok": True, "correlation_id": correlation_id, **data}
    except Exception as exc:
        return structured_error("inspect_database_consistency", exc, correlation_id)


@mcp.tool()
def inspect_kafka_health(correlation_id: str = "") -> dict:
    """Read-only: inspect Kafka event lag/failure counts and outbox backlog."""
    try:
        with readonly_db_session() as db:
            lag_total = db.scalar(select(func.coalesce(func.sum(KafkaEvent.lag_count), 0))) or 0
            failed_events = (
                db.scalar(
                    select(func.count())
                    .select_from(KafkaEvent)
                    .where(KafkaEvent.status.in_(["FAILED", "LAGGING"]))
                )
                or 0
            )
            outbox_pending = (
                db.scalar(
                    select(func.count())
                    .select_from(OutboxEvent)
                    .where(OutboxEvent.status == "PENDING")
                )
                or 0
            )
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "event_bus_mode": settings.event_bus_mode,
                "kafka_lag_total": int(lag_total),
                "kafka_failed_events": int(failed_events),
                "outbox_pending": int(outbox_pending),
            }
    except Exception as exc:
        return structured_error("inspect_kafka_health", exc, correlation_id)


@mcp.tool()
def inspect_consumer_lag(
    transaction_id: str,
    merchant_reference: str,
    correlation_id: str = "",
) -> dict:
    """Read-only: inspect transaction-correlated Kafka events and consumer lag."""
    try:
        txn_id = clean_id(transaction_id, field_name="transaction_id", max_len=64)
        mref = clean_id(merchant_reference, field_name="merchant_reference", max_len=128)
        with readonly_db_session() as db:
            data = inspect_kafka_events(db, txn_id, mref, correlation_id.strip() or None)
            return {"ok": True, "correlation_id": correlation_id, **data}
    except Exception as exc:
        return structured_error("inspect_consumer_lag", exc, correlation_id)


@mcp.tool()
def inspect_recent_deployments(limit: int = 10, correlation_id: str = "") -> dict:
    """Read-only: inspect bounded recent service deployments."""
    try:
        bounded = clamp_limit(limit, default=10, max_limit=20)
        with readonly_db_session() as db:
            deployments = _inspect_recent_deployments(db, limit=bounded)
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "deployments": deployments,
                "count": len(deployments),
            }
    except Exception as exc:
        return structured_error("inspect_recent_deployments", exc, correlation_id)


if __name__ == "__main__":
    mcp.run(transport="stdio")
