from datetime import datetime
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base, utc_now


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    merchant_reference: Mapped[str] = mapped_column(
        String(128), index=True, nullable=False
    )
    provider_transaction_id: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True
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
    order_status: Mapped[str] = mapped_column(String(32), nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="PREPAID")
    gst_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal("0.00"))
    cgst_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal("0.00"))
    sgst_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal("0.00"))
    igst_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal("0.00"))
    shipping_state: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shipping_pin: Mapped[str | None] = mapped_column(String(12), nullable=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    data_origin: Mapped[str] = mapped_column(String(32), nullable=False, default="SYNTHETIC")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        Index("ix_orders_merchant_ref_created", "merchant_reference", "created_at"),
    )
