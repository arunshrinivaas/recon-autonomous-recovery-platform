import json
import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.outbox import OutboxEvent
from backend.app.models.transaction import Transaction
from backend.app.services.incident_service import IncidentService
from backend.app.services.reconciliation_engine import ReconciliationEngine

logger = logging.getLogger("recon.outbox")


class OutboxService:
    """Transactional outbox for durable, deduplicated transaction monitoring."""

    def __init__(self, db: Session):
        self.db = db

    def ingest_transaction(
        self,
        *,
        txn_id: str,
        provider_transaction_id: str,
        merchant_reference: str,
        amount: Decimal,
        currency: str,
        payment_status: str,
        idempotency_key: str | None = None,
        created_at: datetime | None = None,
    ) -> tuple[Transaction, OutboxEvent, bool]:
        """Atomically record a transaction and its outbox event in one DB transaction."""
        existing = self.db.scalar(
            select(Transaction).where(
                Transaction.provider_transaction_id == provider_transaction_id
            )
        )
        if existing:
            existing_event = self.db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.dedup_key == f"txn_ingest:{provider_transaction_id}"
                )
            )
            return existing, existing_event, False

        now = created_at or utc_now()
        txn = Transaction(
            id=txn_id,
            provider_transaction_id=provider_transaction_id,
            merchant_reference=merchant_reference,
            idempotency_key=idempotency_key,
            amount=Decimal(amount),
            currency=currency.upper(),
            payment_status=payment_status.upper(),
            created_at=now,
            updated_at=now,
        )
        event = OutboxEvent(
            id=f"out_{uuid.uuid4().hex[:12]}",
            event_type="TRANSACTION_INGESTED",
            aggregate_type="transaction",
            aggregate_id=txn.id,
            dedup_key=f"txn_ingest:{provider_transaction_id}",
            payload_json=json.dumps({"transaction_id": txn.id}),
            status="PENDING",
            created_at=now,
        )
        self.db.add(txn)
        self.db.add(event)
        self.db.commit()
        self.db.refresh(txn)
        self.db.refresh(event)
        return txn, event, True

    def claim_pending_events(
        self, worker_id: str = "worker-1", limit: int = 50, stale_seconds: int = 60
    ) -> list[OutboxEvent]:
        """Claim PENDING events or recover expired CLAIMED leases.

        Uses SELECT ... FOR UPDATE SKIP LOCKED on PostgreSQL so concurrent workers
        never double-claim events, and releases row locks immediately on commit
        before any downstream investigation or LLM calls.
        """
        stale_cutoff = utc_now() - timedelta(seconds=stale_seconds)
        is_pg = self.db.bind is not None and self.db.bind.dialect.name == "postgresql"

        stmt = (
            select(OutboxEvent)
            .where(
                (OutboxEvent.status == "PENDING")
                | (
                    (OutboxEvent.status == "CLAIMED")
                    & (OutboxEvent.claimed_at < stale_cutoff)
                )
            )
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
        )
        if is_pg:
            stmt = stmt.with_for_update(skip_locked=True)

        pending = list(self.db.scalars(stmt).all())
        now = utc_now()
        for evt in pending:
            evt.status = "CLAIMED"
            evt.claimed_by = worker_id
            evt.claimed_at = now
        self.db.commit()
        return pending

    def process_event(
        self, event: OutboxEvent, orchestrator=None
    ) -> dict:
        """Validate, match, detect anomalies, create incident, and dispatch investigation."""
        try:
            payload = json.loads(event.payload_json)
            txn_id = payload.get("transaction_id") or event.aggregate_id
            txn = self.db.get(Transaction, txn_id)
            if not txn:
                event.status = "FAILED"
                event.last_error = f"Transaction {txn_id} not found."
                self.db.commit()
                return {"status": "failed", "error": event.last_error}

            engine = ReconciliationEngine(self.db)
            incident_service = IncidentService(self.db)
            outcome = engine.reconcile_transaction(txn)

            created_incidents = []
            if outcome.anomalies:
                for anomaly in outcome.anomalies:
                    inc, is_new = incident_service.create_or_get_unresolved(
                        transaction_id=txn.id,
                        anomaly=anomaly,
                        evidence=outcome.evidence,
                    )
                    if is_new:
                        created_incidents.append(inc)

            event.status = "PROCESSED"
            event.processed_at = utc_now()
            self.db.commit()

            # Automatically dispatch investigation for newly created incidents
            if orchestrator and created_incidents:
                for inc in created_incidents:
                    try:
                        orchestrator.investigate(self.db, inc)
                    except Exception as inv_err:
                        logger.warning(
                            "Auto-investigation error for %s: %s", inc.id, inv_err
                        )

            return {
                "status": "processed",
                "anomalies": len(outcome.anomalies),
                "incidents_created": len(created_incidents),
            }
        except Exception as exc:
            event.retry_count += 1
            event.last_error = str(exc)
            event.status = "FAILED" if event.retry_count >= 3 else "PENDING"
            self.db.commit()
            logger.exception("Outbox event %s failed", event.id)
            return {"status": "error", "error": str(exc)}

    def process_pending_batch(
        self, worker_id: str = "worker-1", limit: int = 100, orchestrator=None
    ) -> int:
        events = self.claim_pending_events(worker_id=worker_id, limit=limit)
        for evt in events:
            self.process_event(evt, orchestrator=orchestrator)
        return len(events)

    def recover_missed_transactions(self) -> int:
        """Backfill outbox events for any historical transactions missing an outbox entry."""
        all_txns = self.db.scalars(select(Transaction)).all()
        existing_keys = set(
            self.db.scalars(select(OutboxEvent.dedup_key)).all()
        )
        added = 0
        for txn in all_txns:
            if txn.data_origin == "AUREN":
                continue
            dedup = f"txn_ingest:{txn.provider_transaction_id}"
            if dedup not in existing_keys:
                evt = OutboxEvent(
                    id=f"out_{uuid.uuid4().hex[:12]}",
                    event_type="TRANSACTION_INGESTED",
                    aggregate_type="transaction",
                    aggregate_id=txn.id,
                    dedup_key=dedup,
                    payload_json=json.dumps({"transaction_id": txn.id}),
                    status="PENDING",
                    created_at=utc_now(),
                )
                self.db.add(evt)
                existing_keys.add(dedup)
                added += 1
        if added:
            self.db.commit()
        return added
