"""Incremental, versioned RAG ingestion for verified historical incidents and markdown runbooks."""

import json
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.incident import Incident
from backend.app.models.rag import RagChunk, RagDocument
from backend.app.models.recovery import Recovery
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import ModelGateway, model_gateway
from backend.app.services.rag.chunker import (
    ChunkPiece,
    build_verified_incident_summary,
    chunk_markdown,
    sha256_text,
)
from backend.app.services.rag.pii_redactor import redact_pii


@dataclass(frozen=True)
class IngestionResult:
    source_type: str
    source_id: str
    status: str  # INGESTED | UPDATED | UNCHANGED | SKIPPED_INELIGIBLE
    version: int | None = None
    chunks_total: int = 0
    chunks_embedded: int = 0
    embedding_available: bool = False
    reason: str | None = None


class RagIngestionService:
    """Ingests verified historical incidents and versioned markdown runbooks."""

    def __init__(self, db: Session, gateway: ModelGateway | None = None):
        self.db = db
        self.gateway = gateway or model_gateway

    def _embed_pieces(
        self,
        pieces: list[ChunkPiece],
        *,
        reusable_embeddings: dict[str, tuple[list[float], str | None, str | None]] | None = None,
    ) -> tuple[list[tuple[list[float] | None, str | None, str | None]], int, bool]:
        reusable = reusable_embeddings or {}
        to_embed_indices: list[int] = []
        to_embed_texts: list[str] = []
        results: list[tuple[list[float] | None, str | None, str | None]] = [
            (None, None, None) for _ in pieces
        ]

        for i, p in enumerate(pieces):
            if p.content_hash in reusable:
                results[i] = reusable[p.content_hash]
            else:
                to_embed_indices.append(i)
                to_embed_texts.append(f"{p.section_heading}\n{p.content}")

        if not to_embed_texts:
            embedded_count = sum(1 for v, _, _ in results if v is not None)
            return results, embedded_count, True

        emb_resp = self.gateway.embed_texts(to_embed_texts, task_type="RETRIEVAL_DOCUMENT")
        if emb_resp.available and len(emb_resp.embeddings) == len(to_embed_texts):
            ver_tag = f"{emb_resp.dimensions}d"
            for pos, vec in zip(to_embed_indices, emb_resp.embeddings):
                results[pos] = (vec, emb_resp.model, ver_tag)
            embedded_count = sum(1 for v, _, _ in results if v is not None)
            return results, embedded_count, True

        embedded_count = sum(1 for v, _, _ in results if v is not None)
        return results, embedded_count, False

    def ingest_runbook(
        self,
        *,
        source_id: str,
        title: str,
        markdown_text: str,
        source_path: str | None = None,
        doc_version: str | None = None,
        service_tags: list[str] | None = None,
        metadata: dict | None = None,
    ) -> IngestionResult:
        redacted = redact_pii(markdown_text).strip()
        content_hash = sha256_text(redacted)

        active_doc = self.db.scalar(
            select(RagDocument)
            .where(
                RagDocument.source_type == "RUNBOOK",
                RagDocument.source_id == source_id,
                RagDocument.status == "ACTIVE",
            )
            .order_by(RagDocument.version.desc())
        )
        if active_doc and active_doc.content_hash == content_hash:
            existing_chunks = self.db.scalars(
                select(RagChunk).where(RagChunk.document_id == active_doc.id)
            ).all()
            return IngestionResult(
                source_type="RUNBOOK",
                source_id=source_id,
                status="UNCHANGED",
                version=active_doc.version,
                chunks_total=len(existing_chunks),
                chunks_embedded=sum(1 for c in existing_chunks if c.embedding is not None),
                embedding_available=all(c.embedding is not None for c in existing_chunks) if existing_chunks else False,
            )

        reusable: dict[str, tuple[list[float], str | None, str | None]] = {}
        next_version = 1
        if active_doc:
            next_version = active_doc.version + 1
            for old_c in self.db.scalars(
                select(RagChunk).where(RagChunk.document_id == active_doc.id)
            ).all():
                if old_c.embedding is not None:
                    reusable[old_c.content_hash] = (
                        old_c.embedding,
                        old_c.embedding_model,
                        old_c.embedding_version,
                    )
            active_doc.status = "SUPERSEDED"
            active_doc.updated_at = utc_now()

        pieces = chunk_markdown(redacted, doc_title=title)
        vectors, embedded_count, emb_ok = self._embed_pieces(pieces, reusable_embeddings=reusable)

        now = utc_now()
        doc_meta = {
            **(metadata or {}),
            "service_tags": service_tags or [],
            "source_type": "RUNBOOK",
        }
        doc = RagDocument(
            id=f"ragdoc_{uuid.uuid4().hex[:12]}",
            source_type="RUNBOOK",
            source_id=source_id,
            version=next_version,
            doc_version=doc_version or f"v{next_version}",
            status="ACTIVE",
            title=title,
            source_path=source_path,
            content_hash=content_hash,
            metadata_json=json.dumps(doc_meta),
            merchant_id=None,
            is_synthetic=False,
            created_at=now,
            updated_at=now,
        )
        self.db.add(doc)
        self.db.flush()

        for piece, (vec, emb_model, emb_ver) in zip(pieces, vectors):
            self.db.add(
                RagChunk(
                    id=f"ragchk_{uuid.uuid4().hex[:12]}",
                    document_id=doc.id,
                    chunk_index=piece.chunk_index,
                    section_heading=piece.section_heading,
                    heading_path=piece.heading_path,
                    content=piece.content,
                    content_hash=piece.content_hash,
                    metadata_json=json.dumps(doc_meta),
                    embedding=vec,
                    embedding_model=emb_model,
                    embedding_version=emb_ver,
                    created_at=now,
                )
            )
        self.db.commit()

        return IngestionResult(
            source_type="RUNBOOK",
            source_id=source_id,
            status="UPDATED" if active_doc else "INGESTED",
            version=next_version,
            chunks_total=len(pieces),
            chunks_embedded=embedded_count,
            embedding_available=emb_ok,
        )

    def ingest_runbooks_dir(self, directory: str | Path = "docs/runbooks") -> list[IngestionResult]:
        root = Path(directory)
        if not root.exists():
            return []
        results: list[IngestionResult] = []
        for path in sorted(root.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            first_line = next((l.lstrip("# ").strip() for l in text.splitlines() if l.strip()), path.stem)
            results.append(
                self.ingest_runbook(
                    source_id=f"runbook:{path.stem}",
                    title=first_line,
                    markdown_text=text,
                    source_path=str(path),
                    service_tags=[path.stem],
                )
            )
        return results

    def ingest_verified_incident(self, incident_id: str) -> IngestionResult:
        incident = self.db.get(Incident, incident_id)
        if not incident:
            return IngestionResult(
                source_type="HISTORICAL_INCIDENT",
                source_id=incident_id,
                status="SKIPPED_INELIGIBLE",
                reason="Incident not found.",
            )
        if incident.status != "RESOLVED":
            return IngestionResult(
                source_type="HISTORICAL_INCIDENT",
                source_id=incident_id,
                status="SKIPPED_INELIGIBLE",
                reason=f"Incident status '{incident.status}' is not RESOLVED.",
            )

        recovery = self.db.scalar(
            select(Recovery).where(
                Recovery.incident_id == incident.id,
                Recovery.verification_status == "VERIFIED",
                Recovery.execution_status == "COMPLETED",
            )
        )
        if not recovery:
            return IngestionResult(
                source_type="HISTORICAL_INCIDENT",
                source_id=incident_id,
                status="SKIPPED_INELIGIBLE",
                reason="No VERIFIED & COMPLETED recovery found for incident.",
            )

        txn = self.db.get(Transaction, incident.transaction_id)
        if not txn:
            return IngestionResult(
                source_type="HISTORICAL_INCIDENT",
                source_id=incident_id,
                status="SKIPPED_INELIGIBLE",
                reason="Parent transaction not found.",
            )

        summary = build_verified_incident_summary(incident, recovery, txn)
        content_hash = sha256_text(summary)

        active_doc = self.db.scalar(
            select(RagDocument)
            .where(
                RagDocument.source_type == "HISTORICAL_INCIDENT",
                RagDocument.source_id == incident.id,
                RagDocument.status == "ACTIVE",
            )
            .order_by(RagDocument.version.desc())
        )
        if active_doc and active_doc.content_hash == content_hash:
            existing_chunks = self.db.scalars(
                select(RagChunk).where(RagChunk.document_id == active_doc.id)
            ).all()
            return IngestionResult(
                source_type="HISTORICAL_INCIDENT",
                source_id=incident.id,
                status="UNCHANGED",
                version=active_doc.version,
                chunks_total=len(existing_chunks),
                chunks_embedded=sum(1 for c in existing_chunks if c.embedding is not None),
                embedding_available=all(c.embedding is not None for c in existing_chunks) if existing_chunks else False,
            )

        next_version = 1
        if active_doc:
            next_version = active_doc.version + 1
            active_doc.status = "SUPERSEDED"
            active_doc.updated_at = utc_now()

        piece = ChunkPiece(
            chunk_index=0,
            section_heading=f"{incident.incident_type} ({recovery.operation_type})",
            heading_path=f"Historical Incident > {incident.incident_type}",
            content=summary,
            content_hash=content_hash,
        )
        vectors, embedded_count, emb_ok = self._embed_pieces([piece])
        vec, emb_model, emb_ver = vectors[0]

        now = utc_now()
        doc_meta = {
            "source_type": "HISTORICAL_INCIDENT",
            "incident_id": incident.id,
            "incident_type": incident.incident_type,
            "severity": incident.severity,
            "operation_type": recovery.operation_type,
            "verification_status": recovery.verification_status,
            "data_origin": txn.data_origin,
            "is_synthetic": txn.is_synthetic,
            "merchant_id": txn.merchant_id,
        }
        doc = RagDocument(
            id=f"ragdoc_{uuid.uuid4().hex[:12]}",
            source_type="HISTORICAL_INCIDENT",
            source_id=incident.id,
            version=next_version,
            doc_version=f"v{next_version}",
            status="ACTIVE",
            title=f"{incident.incident_type} — {recovery.operation_type}",
            source_path=None,
            content_hash=content_hash,
            metadata_json=json.dumps(doc_meta),
            merchant_id=txn.merchant_id,
            is_synthetic=txn.is_synthetic,
            created_at=now,
            updated_at=now,
        )
        self.db.add(doc)
        self.db.flush()

        self.db.add(
            RagChunk(
                id=f"ragchk_{uuid.uuid4().hex[:12]}",
                document_id=doc.id,
                chunk_index=0,
                section_heading=piece.section_heading,
                heading_path=piece.heading_path,
                content=piece.content,
                content_hash=piece.content_hash,
                metadata_json=json.dumps(doc_meta),
                embedding=vec,
                embedding_model=emb_model,
                embedding_version=emb_ver,
                created_at=now,
            )
        )
        self.db.commit()

        return IngestionResult(
            source_type="HISTORICAL_INCIDENT",
            source_id=incident.id,
            status="UPDATED" if active_doc else "INGESTED",
            version=next_version,
            chunks_total=1,
            chunks_embedded=embedded_count,
            embedding_available=emb_ok,
        )

    def ingest_all_verified_incidents(self, limit: int = 500) -> list[IngestionResult]:
        resolved_ids = self.db.scalars(
            select(Incident.id).where(Incident.status == "RESOLVED").limit(limit)
        ).all()
        return [self.ingest_verified_incident(inc_id) for inc_id in resolved_ids]
