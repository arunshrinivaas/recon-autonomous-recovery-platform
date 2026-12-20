"""enable pgvector and add rag_documents and rag_chunks tables

Revision ID: b4c9d1e2f301
Revises: aa0a54aa2dad
Create Date: 2026-12-18 21:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import TSVECTOR


revision: str = "b4c9d1e2f301"
down_revision: Union[str, Sequence[str], None] = "aa0a54aa2dad"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "rag_documents",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("doc_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("merchant_id", sa.String(length=64), nullable=True),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_type", "source_id", "version", name="uq_rag_doc_source_version"),
    )
    op.create_index(op.f("ix_rag_documents_source_type"), "rag_documents", ["source_type"], unique=False)
    op.create_index(op.f("ix_rag_documents_source_id"), "rag_documents", ["source_id"], unique=False)
    op.create_index(op.f("ix_rag_documents_status"), "rag_documents", ["status"], unique=False)
    op.create_index(op.f("ix_rag_documents_content_hash"), "rag_documents", ["content_hash"], unique=False)
    op.create_index(op.f("ix_rag_documents_merchant_id"), "rag_documents", ["merchant_id"], unique=False)
    op.create_index(op.f("ix_rag_documents_is_synthetic"), "rag_documents", ["is_synthetic"], unique=False)
    op.create_index("ix_rag_docs_source_status", "rag_documents", ["source_type", "source_id", "status"], unique=False)

    embedding_col_type = Vector(768) if is_pg else sa.Text()
    tsv_col_type = TSVECTOR() if is_pg else sa.Text()

    op.create_table(
        "rag_chunks",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("document_id", sa.String(length=64), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section_heading", sa.Text(), nullable=True),
        sa.Column("heading_path", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("embedding", embedding_col_type, nullable=True),
        sa.Column("embedding_model", sa.String(length=64), nullable=True),
        sa.Column("embedding_version", sa.String(length=64), nullable=True),
        sa.Column("search_tsv", tsv_col_type, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["rag_documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_rag_chunk_doc_idx"),
    )
    op.create_index(op.f("ix_rag_chunks_document_id"), "rag_chunks", ["document_id"], unique=False)
    op.create_index(op.f("ix_rag_chunks_content_hash"), "rag_chunks", ["content_hash"], unique=False)

    if is_pg:
        op.execute(
            "CREATE INDEX ix_rag_chunks_embedding_hnsw ON rag_chunks USING hnsw (embedding vector_cosine_ops)"
        )
        op.execute(
            "CREATE INDEX ix_rag_chunks_search_tsv_gin ON rag_chunks USING gin (search_tsv)"
        )
        op.execute(
            """
            CREATE OR REPLACE FUNCTION rag_chunks_tsv_trigger() RETURNS trigger AS $$
            BEGIN
                NEW.search_tsv := to_tsvector(
                    'english',
                    coalesce(NEW.section_heading, '') || ' ' || coalesce(NEW.content, '')
                );
                RETURN NEW;
            END
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_rag_chunks_tsv
            BEFORE INSERT OR UPDATE OF section_heading, content ON rag_chunks
            FOR EACH ROW EXECUTE FUNCTION rag_chunks_tsv_trigger();
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_rag_chunks_tsv ON rag_chunks")
        op.execute("DROP FUNCTION IF EXISTS rag_chunks_tsv_trigger()")
        op.execute("DROP INDEX IF EXISTS ix_rag_chunks_search_tsv_gin")
        op.execute("DROP INDEX IF EXISTS ix_rag_chunks_embedding_hnsw")

    op.drop_index(op.f("ix_rag_chunks_content_hash"), table_name="rag_chunks")
    op.drop_index(op.f("ix_rag_chunks_document_id"), table_name="rag_chunks")
    op.drop_table("rag_chunks")

    op.drop_index("ix_rag_docs_source_status", table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_is_synthetic"), table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_merchant_id"), table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_content_hash"), table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_status"), table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_source_id"), table_name="rag_documents")
    op.drop_index(op.f("ix_rag_documents_source_type"), table_name="rag_documents")
    op.drop_table("rag_documents")
