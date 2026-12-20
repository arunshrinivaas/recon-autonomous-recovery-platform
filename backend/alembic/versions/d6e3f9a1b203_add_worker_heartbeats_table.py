"""add worker_heartbeats table

Revision ID: d6e3f9a1b203
Revises: c5d2e8f9a102
Create Date: 2026-12-19 15:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6e3f9a1b203"
down_revision: Union[str, Sequence[str], None] = "c5d2e8f9a102"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("worker_id", sa.String(length=120), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="worker"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="STARTING"),
        sa.Column("kafka_connected", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("kafka_groups_healthy", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kafka_groups_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consumers_json", sa.Text(), nullable=True),
        sa.Column("last_cycle_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_worker_heartbeats_worker_id", "worker_heartbeats", ["worker_id"], unique=True)
    op.create_index("ix_worker_heartbeats_last_heartbeat_at", "worker_heartbeats", ["last_heartbeat_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_worker_heartbeats_last_heartbeat_at", table_name="worker_heartbeats")
    op.drop_index("ix_worker_heartbeats_worker_id", table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")
