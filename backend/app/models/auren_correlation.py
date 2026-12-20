from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base, utc_now


class AurenCorrelationState(Base):
    """Durable per-merchant_reference correlation & grace-deadline tracker for AUREN events."""

    __tablename__ = "auren_correlation_states"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    merchant_reference: Mapped[str] = mapped_column(
        String(120), unique=True, index=True, nullable=False
    )
    correlation_id: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    transaction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_state: Mapped[str] = mapped_column(String(40), default="UNKNOWN", nullable=False)
    order_state: Mapped[str] = mapped_column(String(40), default="UNKNOWN", nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )
    last_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolution_state: Mapped[str] = mapped_column(
        String(40), default="OPEN", index=True, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
