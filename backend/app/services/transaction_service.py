from dataclasses import dataclass
from sqlalchemy.orm import Session

from backend.app.repositories.transaction_repository import TransactionRepository
from backend.app.services.incident_service import IncidentService
from backend.app.services.reconciliation_engine import ReconciliationEngine


@dataclass
class ScanSummary:
    transactions_scanned: int
    discrepancies_found: int
    incidents_created: int
    incidents_existing: int


class TransactionService:
    def __init__(self, db: Session):
        self.db = db
        self.txn_repo = TransactionRepository(db)
        self.engine = ReconciliationEngine(db)
        self.incident_service = IncidentService(db)

    def scan_all_transactions(self) -> ScanSummary:
        transactions = self.txn_repo.list_all()
        discrepancies = 0
        created = 0
        existing = 0

        for txn in transactions:
            outcome = self.engine.reconcile_transaction(txn)
            if outcome.anomalies:
                discrepancies += 1
                for anomaly in outcome.anomalies:
                    _, is_new = self.incident_service.create_or_get_unresolved(
                        transaction_id=txn.id,
                        anomaly=anomaly,
                        evidence=outcome.evidence,
                    )
                    if is_new:
                        created += 1
                    else:
                        existing += 1

        self.db.commit()
        return ScanSummary(
            transactions_scanned=len(transactions),
            discrepancies_found=discrepancies,
            incidents_created=created,
            incidents_existing=existing,
        )
