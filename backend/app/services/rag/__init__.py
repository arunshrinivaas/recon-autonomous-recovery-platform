"""RAG foundation services (Milestone 3.1)."""

from backend.app.services.rag.chunker import ChunkPiece, build_verified_incident_summary, chunk_markdown
from backend.app.services.rag.ingestion_service import IngestionResult, RagIngestionService
from backend.app.services.rag.pii_redactor import redact_pii
from backend.app.services.rag.retrieval_service import (
    RagRetrievalService,
    RetrievalFilters,
    RetrievalResponse,
    RetrievedChunk,
)

__all__ = [
    "ChunkPiece",
    "IngestionResult",
    "RagIngestionService",
    "RagRetrievalService",
    "RetrievalFilters",
    "RetrievalResponse",
    "RetrievedChunk",
    "build_verified_incident_summary",
    "chunk_markdown",
    "redact_pii",
]
