from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from backend.app.models.order import Order
from backend.app.models.transaction import Transaction


@dataclass(frozen=True)
class MatchResult:
    matched_orders: list[Order]
    match_strategy: str
    duplicate_order_count: int
    duplicate_transaction_count: int
    amount_matches: bool | None
    currency_matches: bool | None


class TransactionMatcher:
    """Deterministic transaction-to-order matcher.

    Matches strictly by:
    1. Provider transaction ID
    2. Merchant reference
    3. Idempotency key (when present)
    4. Amount and currency as consistency checks only.
    """

    def match(
        self,
        transaction: Transaction,
        candidate_orders: Sequence[Order],
        same_ref_transactions: Sequence[Transaction],
    ) -> MatchResult:
        by_provider = [
            o
            for o in candidate_orders
            if o.provider_transaction_id
            and o.provider_transaction_id == transaction.provider_transaction_id
        ]
        by_merchant = [
            o
            for o in candidate_orders
            if o.merchant_reference == transaction.merchant_reference
        ]
        by_idempotency = [
            o
            for o in candidate_orders
            if transaction.idempotency_key
            and o.idempotency_key == transaction.idempotency_key
        ]

        if by_provider:
            strategy = "provider_transaction_id"
            matched = by_provider
        elif by_idempotency:
            strategy = "idempotency_key"
            matched = by_idempotency
        elif by_merchant:
            strategy = "merchant_reference"
            matched = by_merchant
        else:
            strategy = "none"
            matched = []

        # Also check if multiple orders share the same merchant reference
        duplicate_order_count = len(by_merchant) if len(by_merchant) > 1 else 0
        duplicate_transaction_count = (
            len(same_ref_transactions) if len(same_ref_transactions) > 1 else 0
        )

        amount_matches: bool | None = None
        currency_matches: bool | None = None
        if matched:
            primary = matched[0]
            txn_amt = Decimal(transaction.amount)
            ord_amt = Decimal(primary.amount)
            amount_matches = txn_amt == ord_amt
            currency_matches = (
                transaction.currency.upper() == primary.currency.upper()
            )

        return MatchResult(
            matched_orders=matched,
            match_strategy=strategy,
            duplicate_order_count=duplicate_order_count,
            duplicate_transaction_count=duplicate_transaction_count,
            amount_matches=amount_matches,
            currency_matches=currency_matches,
        )
