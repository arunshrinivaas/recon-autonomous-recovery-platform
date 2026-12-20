from dataclasses import dataclass
from decimal import Decimal
from sqlalchemy.orm import Session

from backend.app.models.transaction import Transaction
from backend.app.repositories.order_repository import OrderRepository
from backend.app.repositories.transaction_repository import TransactionRepository
from backend.app.services.anomaly_detector import AnomalyDetector, DetectedAnomaly
from backend.app.services.transaction_matcher import MatchResult, TransactionMatcher


@dataclass
class ReconciliationOutcome:
    transaction: Transaction
    match: MatchResult
    anomalies: list[DetectedAnomaly]
    status: str  # "RECONCILED" or "DISCREPANCY"
    evidence: dict


class ReconciliationEngine:
    """Deterministic reconciliation pipeline."""

    def __init__(self, db: Session):
        self.db = db
        self.txn_repo = TransactionRepository(db)
        self.order_repo = OrderRepository(db)
        self.matcher = TransactionMatcher()
        self.detector = AnomalyDetector()

    def reconcile_transaction(self, transaction: Transaction) -> ReconciliationOutcome:
        candidate_orders = self.order_repo.find_matching_orders(
            provider_transaction_id=transaction.provider_transaction_id,
            merchant_reference=transaction.merchant_reference,
            idempotency_key=transaction.idempotency_key,
        )
        same_ref_txns = self.txn_repo.list_by_merchant_reference(
            transaction.merchant_reference
        )

        match = self.matcher.match(transaction, candidate_orders, same_ref_txns)
        anomalies = self.detector.detect(transaction, match)
        status = "DISCREPANCY" if anomalies else "RECONCILED"

        evidence = {
            "transaction": {
                "id": transaction.id,
                "provider_transaction_id": transaction.provider_transaction_id,
                "merchant_reference": transaction.merchant_reference,
                "amount": str(Decimal(transaction.amount)),
                "currency": transaction.currency,
                "payment_status": transaction.payment_status,
            },
            "matching": {
                "strategy": match.match_strategy,
                "matched_order_ids": [o.id for o in match.matched_orders],
                "matched_orders_count": len(match.matched_orders),
                "duplicate_order_count": match.duplicate_order_count,
                "duplicate_transaction_count": match.duplicate_transaction_count,
                "amount_matches": match.amount_matches,
                "currency_matches": match.currency_matches,
            },
            "checks": {
                "payment_provider_verification": (
                    "verified"
                    if transaction.payment_status.upper() in {"SUCCEEDED", "CAPTURED", "PAID"}
                    else "pending"
                    if transaction.payment_status.upper() in {"PENDING", "PROCESSING", "AUTHORIZED"}
                    else "failed"
                ),
                "order_database_verification": (
                    "verified" if len(match.matched_orders) == 1 else "mismatch"
                ),
                "duplicate_transaction_check": (
                    "verified"
                    if match.duplicate_order_count <= 1 and match.duplicate_transaction_count <= 1
                    else "mismatch"
                ),
                "amount_currency_matching": (
                    "verified"
                    if match.amount_matches is True and match.currency_matches is True
                    else "pending"
                    if match.amount_matches is None
                    else "mismatch"
                ),
            },
            "anomalies": [
                {
                    "incident_type": a.incident_type,
                    "severity": a.severity,
                    "description": a.description,
                }
                for a in anomalies
            ],
        }

        return ReconciliationOutcome(
            transaction=transaction,
            match=match,
            anomalies=anomalies,
            status=status,
            evidence=evidence,
        )
