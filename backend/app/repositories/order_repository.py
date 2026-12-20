from typing import Sequence
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.models.order import Order


class OrderRepository:
    def __init__(self, db: Session):
        self.db = db

    def find_matching_orders(
        self,
        provider_transaction_id: str,
        merchant_reference: str,
        idempotency_key: str | None = None,
    ) -> Sequence[Order]:
        conditions = [
            Order.provider_transaction_id == provider_transaction_id,
            Order.merchant_reference == merchant_reference,
        ]
        if idempotency_key:
            conditions.append(Order.idempotency_key == idempotency_key)

        stmt = select(Order).where(or_(*conditions)).order_by(Order.created_at.asc())
        return self.db.scalars(stmt).all()

    def list_by_merchant_reference(self, merchant_reference: str) -> Sequence[Order]:
        stmt = select(Order).where(Order.merchant_reference == merchant_reference)
        return self.db.scalars(stmt).all()
