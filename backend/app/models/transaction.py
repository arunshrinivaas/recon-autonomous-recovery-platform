from datetime import datetime
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database import Base, utc_now


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider_transaction_id: Mapped[str] = mapped_column(
        String(128), unique=True, index=True, nullable=False
    )
    merchant_reference: Mapped[str] = mapped_column(
        String(128), index=True, nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True
    )
    correlation_id: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True
    )
    customer_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    merchant_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="INR")
    payment_status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False, default="UPI")
    gateway_name: Mapped[str] = mapped_column(String(64), nullable=False, default="IndiPay-SIM")
    psp_bank: Mapped[str] = mapped_column(String(64), nullable=False, default="SuryaBank-SIM")
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    response_time_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    data_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="SYNTHETIC")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    incidents = relationship(
        "Incident", back_populates="transaction", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_transactions_ref_status", "merchant_reference", "payment_status"),
    )
