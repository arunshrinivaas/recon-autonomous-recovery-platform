"""add auren_correlation_states table

Revision ID: c5d2e8f9a102
Revises: b4c9d1e2f301
Create Date: 2026-12-19 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c5d2e8f9a102"
down_revision: Union[str, Sequence[str], None] = "b4c9d1e2f301"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "auren_correlation_states",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("merchant_reference", sa.String(length=120), nullable=False),
        sa.Column("correlation_id", sa.String(length=120), nullable=False),
        sa.Column("transaction_id", sa.String(length=64), nullable=True),
        sa.Column("payment_state", sa.String(length=40), nullable=False, server_default="UNKNOWN"),
        sa.Column("order_state", sa.String(length=40), nullable=False, server_default="UNKNOWN"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_state", sa.String(length=40), nullable=False, server_default="OPEN"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_auren_correlation_states_merchant_reference",
        "auren_correlation_states",
        ["merchant_reference"],
        unique=True,
    )
    op.create_index(
        "ix_auren_correlation_states_correlation_id",
        "auren_correlation_states",
        ["correlation_id"],
        unique=False,
    )
    op.create_index(
        "ix_auren_correlation_states_deadline_at",
        "auren_correlation_states",
        ["deadline_at"],
        unique=False,
    )
    op.create_index(
        "ix_auren_correlation_states_resolution_state",
        "auren_correlation_states",
        ["resolution_state"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_auren_correlation_states_resolution_state", table_name="auren_correlation_states")
    op.drop_index("ix_auren_correlation_states_deadline_at", table_name="auren_correlation_states")
    op.drop_index("ix_auren_correlation_states_correlation_id", table_name="auren_correlation_states")
    op.drop_index("ix_auren_correlation_states_merchant_reference", table_name="auren_correlation_states")
    op.drop_table("auren_correlation_states")
