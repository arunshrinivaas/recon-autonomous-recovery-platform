from typing import Sequence
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models.transaction import Transaction


class TransactionRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, transaction_id: str) -> Transaction | None:
        return self.db.get(Transaction, transaction_id)

    def get_by_provider_id(self, provider_transaction_id: str) -> Transaction | None:
        stmt = select(Transaction).where(
            Transaction.provider_transaction_id == provider_transaction_id
        )
        return self.db.scalar(stmt)

    def list_by_merchant_reference(self, merchant_reference: str) -> Sequence[Transaction]:
        stmt = select(Transaction).where(
            Transaction.merchant_reference == merchant_reference
        )
        return self.db.scalars(stmt).all()

    def list_paginated(self, limit: int = 50, offset: int = 0) -> tuple[Sequence[Transaction], int]:
        total = self.db.scalar(select(func.count()).select_from(Transaction)) or 0
        stmt = (
            select(Transaction)
            .order_by(Transaction.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return self.db.scalars(stmt).all(), total

    def list_all(self) -> Sequence[Transaction]:
        stmt = select(Transaction).order_by(Transaction.created_at.desc())
        return self.db.scalars(stmt).all()
