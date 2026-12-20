"""Hybrid RAG retrieval service (PostgreSQL pgvector + tsvector RRF, SQLite lexical fallback)."""

import json
import logging
import re
import time
from dataclasses import dataclass

from pgvector.sqlalchemy import Vector
from sqlalchemy import cast, func, or_, select
from sqlalchemy.orm import Session

from backend.app.models.incident import Incident
from backend.app.models.rag import RagChunk, RagDocument
from backend.app.models.recovery import Recovery
from backend.app.services.model_gateway import ModelGateway, model_gateway

logger = logging.getLogger("recon.rag.retrieval")

_TOKEN_RE = re.compile(r"[a-z0-9_.-]+", re.IGNORECASE)


@dataclass(frozen=True)
class RetrievalFilters:
    source_type: str | None = None  # RUNBOOK | HISTORICAL_INCIDENT
    incident_type: str | None = None
    service_name: str | None = None
    doc_version: str | None = None
    merchant_id: str | None = None
    include_synthetic: bool = False


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    document_id: str
    title: str
    source_type: str
    source_id: str
    section_heading: str | None
    heading_path: str | None
    content: str
    semantic_rank: int | None
    keyword_rank: int | None
    rrf_score: float
    source_version: str
    source_reference: str
    retrieval_method: str


@dataclass(frozen=True)
class RetrievalResponse:
    results: list[RetrievedChunk]
    retrieval_mode: str  # HYBRID | KEYWORD_ONLY | UNAVAILABLE
    latency_ms: float
    embedding_available: bool
    semantic_count: int
    keyword_count: int
    final_count: int
    error: str | None = None


class RagRetrievalService:
    """Read-only hybrid retrieval combining pgvector cosine similarity and tsvector FTS via RRF."""

    def __init__(
        self,
        db: Session,
        gateway: ModelGateway | None = None,
        *,
        rrf_k: int = 60,
        max_top_k: int = 20,
    ):
        self.db = db
        self.gateway = gateway or model_gateway
        self.rrf_k = max(1, int(rrf_k))
        self.max_top_k = max(1, int(max_top_k))

    def _is_postgresql(self) -> bool:
        return self.db.bind is not None and self.db.bind.dialect.name == "postgresql"

    def _base_eligible_stmt(self, filters: RetrievalFilters):
        stmt = (
            select(RagChunk, RagDocument)
            .join(RagDocument, RagChunk.document_id == RagDocument.id)
            .where(RagDocument.status == "ACTIVE")
        )
        if filters.source_type:
            stmt = stmt.where(RagDocument.source_type == filters.source_type)
        if filters.doc_version:
            stmt = stmt.where(RagDocument.doc_version == filters.doc_version)
        if not filters.include_synthetic:
            stmt = stmt.where(RagDocument.is_synthetic.is_(False))
        if filters.merchant_id:
            stmt = stmt.where(
                or_(
                    RagDocument.merchant_id.is_(None),
                    RagDocument.merchant_id == filters.merchant_id,
                )
            )
        else:
            stmt = stmt.where(RagDocument.merchant_id.is_(None))
        return stmt

    def _passes_metadata_filters(
        self, chunk: RagChunk, doc: RagDocument, filters: RetrievalFilters
    ) -> bool:
        try:
            meta = json.loads(doc.metadata_json or "{}")
        except Exception:
            meta = {}

        if doc.source_type == "HISTORICAL_INCIDENT":
            if str(meta.get("verification_status", "")).upper() != "VERIFIED":
                return False
            inc = self.db.get(Incident, doc.source_id)
            if inc is not None:
                if inc.status != "RESOLVED":
                    return False
                has_verified = self.db.scalar(
                    select(Recovery.id).where(
                        Recovery.incident_id == inc.id,
                        Recovery.verification_status == "VERIFIED",
                        Recovery.execution_status == "COMPLETED",
                    )
                )
                if not has_verified:
                    return False

        if filters.incident_type:
            target_inc = filters.incident_type.strip().upper()
            doc_inc = str(meta.get("incident_type") or "").upper()
            if doc_inc != target_inc and target_inc not in chunk.content.upper():
                return False

        if filters.service_name:
            target_svc = filters.service_name.strip().lower()
            tags = [str(t).lower() for t in (meta.get("service_tags") or [])]
            if (
                target_svc not in tags
                and target_svc not in (doc.source_id or "").lower()
                and target_svc not in chunk.content.lower()
            ):
                return False

        return True

    def _semantic_candidates(
        self,
        query_vec: list[float],
        filters: RetrievalFilters,
        candidate_limit: int,
    ) -> list[tuple[RagChunk, RagDocument]]:
        emb_col = cast(RagChunk.embedding, Vector(768))
        stmt = (
            self._base_eligible_stmt(filters)
            .where(RagChunk.embedding.is_not(None))
            .order_by(emb_col.cosine_distance(query_vec).asc(), RagChunk.id.asc())
            .limit(candidate_limit * 2)
        )
        rows = self.db.execute(stmt).all()
        filtered = [
            (chk, doc)
            for chk, doc in rows
            if self._passes_metadata_filters(chk, doc, filters)
        ]
        return filtered[:candidate_limit]

    def _keyword_candidates_pg(
        self,
        query_text: str,
        filters: RetrievalFilters,
        candidate_limit: int,
    ) -> list[tuple[RagChunk, RagDocument]]:
        safe_tokens = [
            re.sub(r"[^a-z0-9]", "", t.lower())
            for t in _TOKEN_RE.findall(query_text)
        ]
        safe_tokens = [t for t in dict.fromkeys(safe_tokens) if len(t) >= 2]
        if safe_tokens:
            tsq = func.to_tsquery("english", " | ".join(safe_tokens))
        else:
            tsq = func.plainto_tsquery("english", query_text)
        rank_expr = func.ts_rank_cd(RagChunk.search_tsv, tsq)
        stmt = (
            self._base_eligible_stmt(filters)
            .where(RagChunk.search_tsv.op("@@")(tsq))
            .order_by(rank_expr.desc(), RagChunk.id.asc())
            .limit(candidate_limit * 2)
        )
        rows = self.db.execute(stmt).all()
        filtered = [
            (chk, doc)
            for chk, doc in rows
            if self._passes_metadata_filters(chk, doc, filters)
        ]
        return filtered[:candidate_limit]

    def _keyword_candidates_lexical(
        self,
        query_text: str,
        filters: RetrievalFilters,
        candidate_limit: int,
    ) -> list[tuple[RagChunk, RagDocument]]:
        tokens = {t.lower() for t in _TOKEN_RE.findall(query_text) if len(t) >= 2}
        if not tokens:
            return []

        rows = self.db.execute(
            self._base_eligible_stmt(filters).order_by(RagChunk.id.asc())
        ).all()
        scored: list[tuple[float, str, RagChunk, RagDocument]] = []
        for chk, doc in rows:
            if not self._passes_metadata_filters(chk, doc, filters):
                continue
            heading_l = (chk.section_heading or "").lower()
            content_l = chk.content.lower()
            title_l = doc.title.lower()
            score = 0.0
            for tok in tokens:
                if tok in heading_l or tok in title_l:
                    score += 2.0
                if tok in content_l:
                    score += 1.0 + min(content_l.count(tok) - 1, 3) * 0.25
            if score > 0:
                scored.append((score, chk.id, chk, doc))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [(chk, doc) for _, _, chk, doc in scored[:candidate_limit]]

    def retrieve_operational_knowledge(
        self,
        query: str,
        filters: RetrievalFilters | None = None,
        top_k: int = 5,
    ) -> RetrievalResponse:
        t0 = time.perf_counter()
        eff_filters = filters or RetrievalFilters()
        cleaned_query = (query or "").strip()
        bounded_k = max(1, min(int(top_k), self.max_top_k))

        if not cleaned_query:
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            return RetrievalResponse(
                results=[],
                retrieval_mode="UNAVAILABLE",
                latency_ms=latency_ms,
                embedding_available=False,
                semantic_count=0,
                keyword_count=0,
                final_count=0,
                error="Query must be non-empty.",
            )

        candidate_limit = max(bounded_k * 4, 20)
        semantic_rows: list[tuple[RagChunk, RagDocument]] = []
        keyword_rows: list[tuple[RagChunk, RagDocument]] = []
        embedding_available = False
        vector_failed = False
        degraded_reason: str | None = None

        # 1. Semantic retrieval (PostgreSQL pgvector only)
        if self._is_postgresql():
            emb_resp = self.gateway.embed_texts([cleaned_query], task_type="RETRIEVAL_QUERY")
            if emb_resp.available and emb_resp.embeddings:
                embedding_available = True
                try:
                    semantic_rows = self._semantic_candidates(
                        emb_resp.embeddings[0], eff_filters, candidate_limit
                    )
                except Exception as exc:
                    vector_failed = True
                    degraded_reason = f"pgvector search failed: {type(exc).__name__}"
                    logger.warning("rag.retrieve vector_error=%s", type(exc).__name__)
            else:
                degraded_reason = emb_resp.error or "Embedding provider unavailable."

        # 2. Keyword retrieval (PostgreSQL tsvector FTS or SQLite lexical fallback)
        try:
            if self._is_postgresql():
                keyword_rows = self._keyword_candidates_pg(
                    cleaned_query, eff_filters, candidate_limit
                )
            else:
                keyword_rows = self._keyword_candidates_lexical(
                    cleaned_query, eff_filters, candidate_limit
                )
        except Exception as exc:
            logger.warning("rag.retrieve keyword_error=%s", type(exc).__name__)
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            return RetrievalResponse(
                results=[],
                retrieval_mode="UNAVAILABLE",
                latency_ms=latency_ms,
                embedding_available=embedding_available,
                semantic_count=len(semantic_rows),
                keyword_count=0,
                final_count=0,
                error=f"Retrieval failed: {type(exc).__name__}",
            )

        # 3. Reciprocal Rank Fusion (RRF) + Deduplication
        fused: dict[str, dict] = {}
        for rank_idx, (chk, doc) in enumerate(semantic_rows, start=1):
            fused[chk.id] = {
                "chunk": chk,
                "doc": doc,
                "semantic_rank": rank_idx,
                "keyword_rank": None,
                "rrf_score": 1.0 / (self.rrf_k + rank_idx),
            }

        for rank_idx, (chk, doc) in enumerate(keyword_rows, start=1):
            kw_contrib = 1.0 / (self.rrf_k + rank_idx)
            if chk.id in fused:
                fused[chk.id]["keyword_rank"] = rank_idx
                fused[chk.id]["rrf_score"] += kw_contrib
            else:
                fused[chk.id] = {
                    "chunk": chk,
                    "doc": doc,
                    "semantic_rank": None,
                    "keyword_rank": rank_idx,
                    "rrf_score": kw_contrib,
                }

        ordered = sorted(
            fused.values(),
            key=lambda item: (
                -round(item["rrf_score"], 12),
                item["semantic_rank"] if item["semantic_rank"] is not None else 10**9,
                item["keyword_rank"] if item["keyword_rank"] is not None else 10**9,
                item["chunk"].id,
            ),
        )[:bounded_k]

        results: list[RetrievedChunk] = []
        for item in ordered:
            chk: RagChunk = item["chunk"]
            doc: RagDocument = item["doc"]
            sem_r = item["semantic_rank"]
            kw_r = item["keyword_rank"]
            method = (
                "HYBRID"
                if sem_r is not None and kw_r is not None
                else "SEMANTIC_ONLY"
                if sem_r is not None
                else "KEYWORD_ONLY"
            )
            results.append(
                RetrievedChunk(
                    chunk_id=chk.id,
                    document_id=doc.id,
                    title=doc.title,
                    source_type=doc.source_type,
                    source_id=doc.source_id,
                    section_heading=chk.section_heading,
                    heading_path=chk.heading_path,
                    content=chk.content,
                    semantic_rank=sem_r,
                    keyword_rank=kw_r,
                    rrf_score=round(item["rrf_score"], 8),
                    source_version=doc.doc_version,
                    source_reference=doc.source_path or doc.source_id,
                    retrieval_method=method,
                )
            )

        mode = (
            "HYBRID"
            if self._is_postgresql() and embedding_available and not vector_failed
            else "KEYWORD_ONLY"
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 3)
        logger.info(
            "rag.retrieve mode=%s latency_ms=%.2f emb_ok=%s sem=%d kw=%d final=%d",
            mode,
            latency_ms,
            embedding_available,
            len(semantic_rows),
            len(keyword_rows),
            len(results),
        )

        return RetrievalResponse(
            results=results,
            retrieval_mode=mode,
            latency_ms=latency_ms,
            embedding_available=embedding_available,
            semantic_count=len(semantic_rows),
            keyword_count=len(keyword_rows),
            final_count=len(results),
            error=degraded_reason,
        )
