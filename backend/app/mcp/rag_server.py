"""recon-rag-mcp: Strictly read-only STDIO MCP server for hybrid RAG knowledge retrieval."""

from mcp.server.fastmcp import FastMCP
from sqlalchemy import select

from backend.app.agents.tools import retrieve_operational_knowledge as _retrieve_knowledge
from backend.app.mcp.common import (
    clamp_limit,
    clean_id,
    readonly_db_session,
    structured_error,
)
from backend.app.models.incident import Incident
from backend.app.models.rag import RagChunk, RagDocument
from backend.app.models.recovery import Recovery

mcp = FastMCP("recon-rag-mcp")


@mcp.tool()
def retrieve_operational_knowledge(
    query: str,
    incident_type: str = "",
    service_name: str = "",
    source_type: str = "",
    merchant_id: str = "",
    include_synthetic: bool = False,
    top_k: int = 5,
    correlation_id: str = "",
) -> dict:
    """Read-only: retrieve verified historical incidents and active runbooks via hybrid RAG."""
    try:
        cleaned_q = clean_id(query, field_name="query", max_len=500)
        bounded_k = clamp_limit(top_k, default=5, max_limit=10)
        with readonly_db_session() as db:
            res = _retrieve_knowledge(
                db,
                query=cleaned_q,
                incident_type=incident_type.strip() or None,
                service_name=service_name.strip() or None,
                source_type=source_type.strip() or None,
                merchant_id=merchant_id.strip() or None,
                include_synthetic=bool(include_synthetic),
                top_k=bounded_k,
            )
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "untrusted_reference_data": True,
                **res,
            }
    except Exception as exc:
        return structured_error("retrieve_operational_knowledge", exc, correlation_id)


@mcp.tool()
def get_runbook_reference(source_id: str, correlation_id: str = "") -> dict:
    """Read-only: fetch the active version of a runbook by source_id."""
    try:
        sid = clean_id(source_id, field_name="source_id", max_len=128)
        with readonly_db_session() as db:
            doc = db.scalar(
                select(RagDocument)
                .where(
                    RagDocument.source_type == "RUNBOOK",
                    RagDocument.source_id == sid,
                    RagDocument.status == "ACTIVE",
                )
                .order_by(RagDocument.version.desc())
            )
            if not doc:
                return structured_error("get_runbook_reference", f"Active runbook '{sid}' not found.", correlation_id)
            chunks = db.scalars(
                select(RagChunk)
                .where(RagChunk.document_id == doc.id)
                .order_by(RagChunk.chunk_index.asc())
                .limit(10)
            ).all()
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "untrusted_reference_data": True,
                "document_id": doc.id,
                "source_id": doc.source_id,
                "title": doc.title,
                "source_version": doc.doc_version,
                "source_reference": doc.source_path or doc.source_id,
                "sections": [
                    {
                        "chunk_id": c.id,
                        "section_heading": c.section_heading,
                        "heading_path": c.heading_path,
                        "excerpt": c.content[:500],
                    }
                    for c in chunks
                ],
            }
    except Exception as exc:
        return structured_error("get_runbook_reference", exc, correlation_id)


@mcp.tool()
def get_historical_incident_reference(
    incident_id: str,
    merchant_id: str = "",
    include_synthetic: bool = False,
    correlation_id: str = "",
) -> dict:
    """Read-only: fetch a verified & resolved historical incident knowledge record."""
    try:
        inc_id = clean_id(incident_id, field_name="incident_id", max_len=64)
        with readonly_db_session() as db:
            inc = db.get(Incident, inc_id)
            if not inc or inc.status != "RESOLVED":
                return structured_error(
                    "get_historical_incident_reference",
                    f"Eligible resolved incident '{inc_id}' not found.",
                    correlation_id,
                )
            ver = db.scalar(
                select(Recovery.id).where(
                    Recovery.incident_id == inc.id,
                    Recovery.verification_status == "VERIFIED",
                    Recovery.execution_status == "COMPLETED",
                )
            )
            if not ver:
                return structured_error(
                    "get_historical_incident_reference",
                    f"Incident '{inc_id}' does not have a VERIFIED recovery.",
                    correlation_id,
                )
            doc = db.scalar(
                select(RagDocument)
                .where(
                    RagDocument.source_type == "HISTORICAL_INCIDENT",
                    RagDocument.source_id == inc.id,
                    RagDocument.status == "ACTIVE",
                )
                .order_by(RagDocument.version.desc())
            )
            if not doc:
                return structured_error(
                    "get_historical_incident_reference",
                    f"Historical knowledge record for '{inc_id}' not indexed.",
                    correlation_id,
                )
            if doc.is_synthetic and not include_synthetic:
                return structured_error(
                    "get_historical_incident_reference",
                    "Synthetic historical record excluded by policy.",
                    correlation_id,
                )
            if doc.merchant_id and doc.merchant_id != merchant_id.strip():
                return structured_error(
                    "get_historical_incident_reference",
                    "Historical record outside merchant scope.",
                    correlation_id,
                )
            chk = db.scalar(
                select(RagChunk)
                .where(RagChunk.document_id == doc.id)
                .order_by(RagChunk.chunk_index.asc())
            )
            return {
                "ok": True,
                "correlation_id": correlation_id,
                "untrusted_reference_data": True,
                "document_id": doc.id,
                "incident_id": inc.id,
                "title": doc.title,
                "source_version": doc.doc_version,
                "chunk_id": chk.id if chk else None,
                "excerpt": chk.content[:500] if chk else "",
            }
    except Exception as exc:
        return structured_error("get_historical_incident_reference", exc, correlation_id)


if __name__ == "__main__":
    mcp.run(transport="stdio")
