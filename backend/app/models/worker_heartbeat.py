from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base, utc_now


class WorkerHeartbeat(Base):
    """Durable PostgreSQL heartbeat for dedicated RECON background worker health reporting."""

    __tablename__ = "worker_heartbeats"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="worker", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="STARTING", nullable=False)
    kafka_connected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    kafka_groups_healthy: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    kafka_groups_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consumers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_cycle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
