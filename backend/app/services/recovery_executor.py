import json
import uuid
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.order import Order
from backend.app.models.outbox import OutboxEvent
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.repositories.order_repository import OrderRepository
from backend.app.services.auren_client import (
    AurenClientError,
    AurenTimeoutError,
    AurenUnavailableError,
    auren_recovery_client,
)
from backend.app.services.evidence_freshness import (
    compute_evidence_version,
    compute_recovery_binding_hash,
    is_diagnosis_stale,
)
from backend.app.services.observability import log_operational_event, metrics


class RecoveryError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class RecoveryExecutor:
    """Backend-enforced approval, row-locked idempotent execution, and independent verification."""

    def __init__(self, db: Session):
        self.db = db

    def _is_postgresql(self) -> bool:
        return self.db.bind is not None and self.db.bind.dialect.name == "postgresql"

    def _emit_recovery_outbox(
        self, recovery: Recovery, event_type: str, transaction_id: str | None = None
    ) -> None:
        now = utc_now()
        self.db.add(
            OutboxEvent(
                id=f"out_{uuid.uuid4().hex[:12]}",
                event_type=event_type,
                aggregate_type="recovery",
                aggregate_id=recovery.id,
                dedup_key=f"{event_type.lower()}:{recovery.id}:{now.isoformat()}:{uuid.uuid4().hex[:6]}",
                payload_json=json.dumps(
                    {
                        "recovery_id": recovery.id,
                        "incident_id": recovery.incident_id,
                        "transaction_id": transaction_id,
                        "approval_status": recovery.approval_status,
                        "execution_status": recovery.execution_status,
                        "verification_status": recovery.verification_status,
                    }
                ),
                status="PENDING",
                created_at=now,
            )
        )

    def _lock_recovery(self, recovery_id: str) -> Recovery:
        stmt = select(Recovery).where(Recovery.id == recovery_id)
        if self._is_postgresql():
            stmt = stmt.with_for_update()
        rec = self.db.scalar(stmt)
        if not rec:
            raise RecoveryError(404, "Recovery record not found.")
        return rec

    def approve(
        self, recovery: Recovery | str, approver_identity: str, ttl_minutes: int = 30
    ) -> Recovery:
        rec_id = recovery if isinstance(recovery, str) else recovery.id
        recovery = self._lock_recovery(rec_id)

        if recovery.verification_status == "VERIFIED":
            raise RecoveryError(409, "Recovery already verified.")
        if recovery.approval_status == "APPROVED":
            raise RecoveryError(409, "Approval already recorded (replay rejected).")
        if recovery.approval_status == "REJECTED":
            raise RecoveryError(409, "Recovery has already been rejected.")
        if recovery.execution_status == "COMPLETED":
            raise RecoveryError(409, "Recovery already executed.")
        if recovery.execution_status in ("AWAITING_MANUAL_INTERVENTION", "BLOCKED"):
            raise RecoveryError(409, "Recovery is blocked pending a newly validated recovery plan.")

        parent_inc = self.db.get(Incident, recovery.incident_id)
        parent_txn = self.db.get(Transaction, parent_inc.transaction_id) if parent_inc else None
        if parent_inc and parent_txn:
            stale, stale_reason = is_diagnosis_stale(
                self.db, parent_txn, parent_inc, recovery=recovery
            )
            if stale:
                raise RecoveryError(
                    409,
                    f"Cannot approve recovery: {stale_reason} Re-investigate before approving.",
                )
            try:
                ev = json.loads(parent_inc.evidence_json or "{}")
            except Exception:
                ev = {}
            cur_ver = compute_evidence_version(
                self.db, parent_txn, parent_inc, recovery=recovery
            )
            ev["approved_evidence_version"] = cur_ver
            ev["approved_recovery_binding"] = compute_recovery_binding_hash(
                recovery, cur_ver
            )
            parent_inc.evidence_json = json.dumps(ev)

        now = utc_now()
        recovery.approval_status = "APPROVED"
        recovery.approver_identity = approver_identity
        recovery.approved_at = now
        recovery.approval_expires_at = now + timedelta(minutes=ttl_minutes)
        recovery.updated_at = now

        self.db.add(
            AuditLog(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                incident_id=recovery.incident_id,
                actor=approver_identity,
                action="RECOVERY_APPROVED",
                details_json=json.dumps(
                    {
                        "recovery_id": recovery.id,
                        "idempotency_key": recovery.idempotency_key,
                        "expires_at": recovery.approval_expires_at.isoformat(),
                    }
                ),
                created_at=now,
            )
        )
        self._emit_recovery_outbox(recovery, "RECOVERY_APPROVED")
        self.db.commit()
        self.db.refresh(recovery)
        return recovery

    def reject(
        self, recovery: Recovery | str, approver_identity: str, reason: str
    ) -> Recovery:
        rec_id = recovery if isinstance(recovery, str) else recovery.id
        recovery = self._lock_recovery(rec_id)

        if recovery.approval_status in ("APPROVED", "REJECTED"):
            raise RecoveryError(
                409, f"Cannot reject recovery in '{recovery.approval_status}' state."
            )
        if not reason.strip():
            raise RecoveryError(400, "Rejection reason is required.")

        now = utc_now()
        recovery.approval_status = "REJECTED"
        recovery.approver_identity = approver_identity
        recovery.approved_at = now
        recovery.execution_status = "CANCELLED"
        recovery.execution_result = f"Rejected: {reason.strip()}"
        recovery.updated_at = now

        incident = self.db.get(Incident, recovery.incident_id)
        if incident:
            incident.status = "REJECTED"
            incident.updated_at = now

        self.db.add(
            AuditLog(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                incident_id=recovery.incident_id,
                actor=approver_identity,
                action="RECOVERY_REJECTED",
                details_json=json.dumps({"reason": reason.strip()}),
                created_at=now,
            )
        )
        self._emit_recovery_outbox(
            recovery,
            "RECOVERY_REJECTED",
            transaction_id=incident.transaction_id if incident else None,
        )
        self.db.commit()
        self.db.refresh(recovery)
        return recovery

    def execute(self, recovery: Recovery | str, actor: str) -> Recovery:
        # Acquire row-level lock on PostgreSQL before inspecting execution state
        rec_id = recovery if isinstance(recovery, str) else recovery.id
        recovery = self._lock_recovery(rec_id)

        # 1. Idempotency & terminal guards
        if recovery.execution_status == "COMPLETED" or recovery.verification_status == "VERIFIED":
            return recovery
        if recovery.execution_status in ("AWAITING_MANUAL_INTERVENTION", "BLOCKED"):
            raise RecoveryError(
                409,
                "Recovery execution is blocked pending a newly validated recovery plan.",
            )

        # 2. Backend approval enforcement
        if recovery.approval_status != "APPROVED":
            raise RecoveryError(
                403, "Recovery cannot execute without backend-recorded approval."
            )

        now = utc_now()
        if recovery.approval_expires_at:
            expires = recovery.approval_expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=now.tzinfo)
            if now > expires:
                raise RecoveryError(
                    403, "Approval has expired. Re-approval is required."
                )

        incident = self.db.get(Incident, recovery.incident_id)
        if not incident:
            raise RecoveryError(404, "Parent incident not found.")
        txn = self.db.get(Transaction, incident.transaction_id)
        if not txn:
            raise RecoveryError(404, "Parent transaction not found.")

        stale, stale_reason = is_diagnosis_stale(
            self.db, txn, incident, recovery=recovery
        )
        if stale:
            raise RecoveryError(
                409,
                f"Evidence changed before execution: {stale_reason} Revalidation and renewed approval required.",
            )
        try:
            inc_ev_exec = json.loads(incident.evidence_json or "{}")
        except Exception:
            inc_ev_exec = {}
        current_ver = compute_evidence_version(
            self.db, txn, incident, recovery=recovery
        )
        approved_ver = inc_ev_exec.get("approved_evidence_version")
        if approved_ver and approved_ver != current_ver:
            raise RecoveryError(
                409,
                "Underlying evidence changed after approval. Revalidation and renewed approval required before execution.",
            )
        approved_binding = inc_ev_exec.get("approved_recovery_binding")
        if approved_binding and approved_binding != compute_recovery_binding_hash(
            recovery, current_ver
        ):
            raise RecoveryError(
                409,
                "Recovery action or target changed after approval. Revalidation and renewed approval required before execution.",
            )

        # Safety rules (Requirement 6 & Task 5.5 INR/Refund guards)
        if txn.payment_status == "REFUNDED":
            raise RecoveryError(
                409, "Already refunded transactions cannot be recovered as paid orders."
            )
        if txn.payment_status == "PENDING" and recovery.operation_type == "RECONSTRUCT_ORDER":
            raise RecoveryError(
                409, "Pending payments cannot be reconstructed as settled orders."
            )

        existing_orders = OrderRepository(self.db).find_matching_orders(
            txn.provider_transaction_id, txn.merchant_reference, txn.idempotency_key
        )
        if existing_orders and any(
            o.currency.upper() != txn.currency.upper() for o in existing_orders
        ) and recovery.operation_type != "RECONCILE_RECORD":
            raise RecoveryError(
                409,
                f"Currency mismatch ({txn.currency} vs {existing_orders[0].currency}) blocks automatic recovery.",
            )
        if recovery.operation_type == "RETRY_REFUND":
            from backend.app.models.indian_commerce import RefundRecord

            refund_row = self.db.scalar(
                select(RefundRecord).where(RefundRecord.transaction_id == txn.id)
            )
            if refund_row and Decimal(refund_row.refund_amount) > Decimal(txn.amount):
                raise RecoveryError(
                    409,
                    f"Refund amount ({refund_row.refund_amount} {refund_row.currency}) cannot exceed captured amount ({txn.amount} {txn.currency}).",
                )
            if refund_row and refund_row.currency.upper() != txn.currency.upper():
                raise RecoveryError(
                    409,
                    f"Refund currency ({refund_row.currency}) must match transaction currency ({txn.currency}).",
                )

        before_state = {
            "payment_status": txn.payment_status,
            "order_count": len(existing_orders),
            "order_ids": [o.id for o in existing_orders],
        }
        recovery.before_state_json = json.dumps(before_state)
        recovery.execution_status = "EXECUTING"
        checkpoints: list[str] = ["before_state_captured"]

        try:
            if recovery.target == "auren_commerce_api" or txn.data_origin == "AUREN":
                self._execute_auren_recovery(recovery, incident, txn, checkpoints, now)
            else:
                # Execute business mutations inside a savepoint so partial mutations roll back on failure
                with self.db.begin_nested():
                    self._apply_mutation(recovery, txn, existing_orders, checkpoints, now)

            recovery.checkpoint_json = json.dumps(checkpoints)
            recovery.execution_status = "COMPLETED"
            recovery.updated_at = now

            self.db.flush()
            after_orders = OrderRepository(self.db).find_matching_orders(
                txn.provider_transaction_id, txn.merchant_reference, txn.idempotency_key
            )
            recovery.after_state_json = json.dumps(
                {
                    "payment_status": txn.payment_status,
                    "order_count": len(after_orders),
                    "order_ids": [o.id for o in after_orders],
                }
            )

            self.db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor=actor,
                    action="RECOVERY_EXECUTED",
                    details_json=json.dumps(
                        {
                            "recovery_id": recovery.id,
                            "idempotency_key": recovery.idempotency_key,
                            "checkpoints": checkpoints,
                        }
                    ),
                    created_at=now,
                )
            )
            # Run independent verification inside the same locked transaction before committing
            self._emit_recovery_outbox(recovery, "RECOVERY_EXECUTED", transaction_id=txn.id)
            metrics.inc(
                "recon_recoveries_executed_total",
                labels={"operation_type": recovery.operation_type, "status": recovery.execution_status},
            )
            log_operational_event(
                service="recon.recovery_executor",
                event="recovery_executed",
                correlation_id=txn.correlation_id or txn.merchant_reference,
                incident_id=recovery.incident_id,
                outcome=recovery.execution_status,
                details={"operation_type": recovery.operation_type},
            )
            return self._verify_locked(recovery, actor=actor, external_confirmed=False)

        except AurenTimeoutError as exc:
            # Timeout is uncertain: do NOT assume failure or success; keep pending confirmation
            recovery.execution_status = "PENDING_CONFIRMATION"
            recovery.verification_status = "AWAITING_EXTERNAL_CONFIRMATION"
            recovery.execution_result = str(exc)
            checkpoints.append("auren_timeout_uncertain")
            recovery.checkpoint_json = json.dumps(checkpoints)
            recovery.updated_at = utc_now()
            self.db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor=actor,
                    action="RECOVERY_EXECUTION_UNCERTAIN",
                    details_json=json.dumps(
                        {"recovery_id": recovery.id, "idempotency_key": recovery.idempotency_key, "error": str(exc)}
                    ),
                    created_at=utc_now(),
                )
            )
            self.db.commit()
            raise RecoveryError(504, str(exc)) from exc

        except AurenClientError as exc:
            is_permanent_validation = exc.status_code in (400, 409, 422)
            if is_permanent_validation:
                recovery.execution_status = "AWAITING_MANUAL_INTERVENTION"
                recovery.verification_status = "BLOCKED"
                recovery.execution_result = f"Blocked (manual intervention required): {exc.message}"
                checkpoints.append("blocked_invalid_context")
                audit_action = "RECOVERY_BLOCKED_MANUAL_INTERVENTION"
            else:
                recovery.execution_status = "FAILED"
                recovery.execution_result = exc.message
                audit_action = "RECOVERY_EXECUTION_FAILED"
            recovery.checkpoint_json = json.dumps(checkpoints)
            recovery.updated_at = utc_now()
            self.db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor=actor,
                    action=audit_action,
                    details_json=json.dumps(
                        {"recovery_id": recovery.id, "status_code": exc.status_code, "error": exc.message}
                    ),
                    created_at=utc_now(),
                )
            )
            self.db.commit()
            raise RecoveryError(exc.status_code, exc.message) from exc

        except Exception as exc:
            # Savepoint rolled back partial mutations; persist FAILED state & audit cleanly
            recovery.execution_status = "FAILED"
            recovery.execution_result = str(exc)
            recovery.checkpoint_json = json.dumps(checkpoints)
            recovery.updated_at = utc_now()
            self.db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor=actor,
                    action="RECOVERY_EXECUTION_FAILED",
                    details_json=json.dumps(
                        {"recovery_id": recovery.id, "error": str(exc), "checkpoints": checkpoints}
                    ),
                    created_at=utc_now(),
                )
            )
            self.db.commit()
            raise RecoveryError(500, f"Recovery execution failed: {exc}") from exc

    def _validate_auren_reconstruction_items(
        self,
        *,
        envelope: dict,
        payload: dict,
        txn: Transaction,
    ) -> tuple[list[dict], int]:
        items = payload.get("items")
        if not isinstance(items, list) or len(items) == 0:
            raise AurenClientError(
                422,
                "Cannot reconstruct AUREN order: original order items context is missing or empty.",
            )

        expected_paise = (
            envelope.get("amount_paise")
            if envelope.get("amount_paise") is not None
            else payload.get("amount_paise")
        )
        if expected_paise is None:
            expected_paise = int((Decimal(txn.amount) * 100).quantize(Decimal("1")))
        expected_paise = int(expected_paise)
        txn_paise = int((Decimal(txn.amount) * 100).quantize(Decimal("1")))
        if expected_paise != txn_paise:
            raise AurenClientError(
                422,
                f"Cannot reconstruct AUREN order: envelope amount {expected_paise} paise != transaction amount {txn_paise} paise.",
            )

        validated: list[dict] = []
        items_total_paise = 0
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise AurenClientError(422, f"Invalid item entry at index {idx}.")
            variant_id = item.get("variant_id")
            if not isinstance(variant_id, str) or not variant_id.strip():
                raise AurenClientError(422, f"Missing variant_id in reconstruction item {idx}.")
            qty = item.get("quantity")
            if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
                raise AurenClientError(422, f"Invalid quantity '{qty}' in reconstruction item {idx}.")
            unit_price = item.get("unit_price_paise")
            if not isinstance(unit_price, int) or isinstance(unit_price, bool) or unit_price < 0:
                raise AurenClientError(422, f"Missing or invalid unit_price_paise in item {idx}.")
            line_total = item.get("line_total_paise")
            if line_total is None:
                line_total = unit_price * qty
            elif not isinstance(line_total, int) or isinstance(line_total, bool) or line_total != unit_price * qty:
                raise AurenClientError(
                    422,
                    f"Line total mismatch in item {idx}: {line_total} != {unit_price * qty} paise.",
                )
            item_ccy = str(item.get("currency") or payload.get("currency") or txn.currency).upper()
            if item_ccy != txn.currency.upper() or item_ccy != "INR":
                raise AurenClientError(
                    422,
                    f"Currency mismatch in item {idx}: '{item_ccy}' vs '{txn.currency}'.",
                )
            items_total_paise += line_total
            validated.append(
                {
                    "variant_id": variant_id.strip(),
                    "quantity": qty,
                    "unit_price_paise": unit_price,
                    "line_total_paise": line_total,
                    "currency": item_ccy,
                }
            )

        shipping_paise = payload.get("shipping_paise")
        tax_paise = payload.get("tax_paise") or 0
        if shipping_paise is not None:
            if items_total_paise + int(shipping_paise) + int(tax_paise) != expected_paise:
                raise AurenClientError(
                    422,
                    f"Order total mismatch: items ({items_total_paise}) + shipping ({shipping_paise}) + tax ({tax_paise}) != {expected_paise} paise.",
                )
        elif items_total_paise != expected_paise:
            raise AurenClientError(
                422,
                f"Order total mismatch: items ({items_total_paise}) != {expected_paise} paise.",
            )

        return validated, expected_paise

    def _validate_auren_inventory_release_params(
        self,
        *,
        envelope: dict,
        payload: dict,
        txn: Transaction,
    ) -> tuple[str, int]:
        """Require explicit, correlated variant_id and positive integer quantity (no guessed fallbacks)."""
        if not txn.merchant_reference or not str(txn.merchant_reference).strip():
            raise AurenClientError(
                422,
                "Cannot release AUREN inventory: merchant_reference is missing.",
            )
        variant_id = payload.get("variant_id")
        if not isinstance(variant_id, str) or not variant_id.strip():
            raise AurenClientError(
                422,
                "Cannot release AUREN inventory: explicit variant_id is missing from event payload.",
            )
        raw_qty = payload.get("requested_quantity")
        if raw_qty is None:
            raw_qty = payload.get("quantity")
        if not isinstance(raw_qty, int) or isinstance(raw_qty, bool) or raw_qty <= 0:
            raise AurenClientError(
                422,
                "Cannot release AUREN inventory: explicit positive integer quantity is missing from event payload.",
            )
        return variant_id.strip(), raw_qty

    def evaluate_prechecks(self, recovery: Recovery | str) -> dict:
        """Read-only evaluation of execution safety invariants without mutating state or calling AUREN."""
        rec = self.db.get(Recovery, recovery) if isinstance(recovery, str) else recovery
        if not rec:
            raise RecoveryError(404, "Recovery record not found.")

        now = utc_now()
        checks: list[dict] = []

        def _add(
            check_id: str,
            name: str,
            description: str,
            status: str,
            reason: str,
            *,
            mandatory: bool = True,
            blocks_approval: bool = True,
            blocks_execution: bool = True,
        ) -> None:
            checks.append(
                {
                    "check_id": check_id,
                    "name": name,
                    "description": description,
                    "status": status,
                    "reason": reason,
                    "mandatory": mandatory,
                    "blocks_approval": blocks_approval,
                    "blocks_execution": blocks_execution,
                }
            )

        # 1. Blocked / manual intervention guard
        if rec.execution_status in ("AWAITING_MANUAL_INTERVENTION", "BLOCKED"):
            _add(
                "not_blocked_manual",
                "Recovery plan unblocked",
                "Recovery must not be blocked awaiting manual intervention.",
                "FAIL",
                f"Execution is blocked ({rec.execution_status}) pending a newly validated recovery plan.",
            )
        else:
            _add(
                "not_blocked_manual",
                "Recovery plan unblocked",
                "Recovery must not be blocked awaiting manual intervention.",
                "PASS",
                f"Execution status is {rec.execution_status}.",
            )

        # 2. Parent incident & transaction presence
        incident = self.db.get(Incident, rec.incident_id)
        txn = self.db.get(Transaction, incident.transaction_id) if incident else None
        if not incident or not txn:
            _add(
                "parent_records_present",
                "Parent incident & transaction linked",
                "Both parent incident and transaction must exist in RECON.",
                "FAIL",
                "Parent incident or transaction record is missing.",
            )
            return {
                "recovery_id": rec.id,
                "operation_type": rec.operation_type,
                "target": rec.target,
                "overall_status": "FAIL",
                "can_approve": False,
                "can_execute": False,
                "evaluated_at": now,
                "checks": checks,
            }
        _add(
            "parent_records_present",
            "Parent incident & transaction linked",
            "Both parent incident and transaction must exist in RECON.",
            "PASS",
            f"Linked to incident {incident.id} and transaction {txn.merchant_reference}.",
        )

        # 2b. Evidence freshness check
        stale, stale_reason = is_diagnosis_stale(self.db, txn, incident, recovery=rec)
        if stale:
            _add(
                "evidence_freshness",
                "Diagnosis matches current evidence",
                "Investigation diagnosis must reflect the latest transaction and order evidence.",
                "FAIL",
                stale_reason,
                mandatory=True,
                blocks_approval=True,
                blocks_execution=True,
            )
        else:
            _add(
                "evidence_freshness",
                "Diagnosis matches current evidence",
                "Investigation diagnosis must reflect the latest transaction and order evidence.",
                "PASS",
                stale_reason,
                mandatory=True,
                blocks_approval=True,
                blocks_execution=True,
            )

        # 3. Payment not already refunded
        if txn.payment_status == "REFUNDED":
            _add(
                "payment_not_refunded",
                "Payment not refunded",
                "Already refunded transactions cannot be recovered as paid orders.",
                "FAIL",
                "Transaction payment_status is REFUNDED.",
            )
        else:
            _add(
                "payment_not_refunded",
                "Payment not refunded",
                "Already refunded transactions cannot be recovered as paid orders.",
                "PASS",
                f"Payment status is {txn.payment_status}.",
            )

        # 4. Pending payment guard for RECONSTRUCT_ORDER
        if rec.operation_type == "RECONSTRUCT_ORDER":
            if txn.payment_status == "PENDING":
                _add(
                    "payment_settled_for_reconstruct",
                    "Payment settled before order reconstruction",
                    "Pending payments must not be reconstructed as settled orders.",
                    "FAIL",
                    "Payment status is PENDING.",
                )
            elif txn.payment_status == "SUCCEEDED":
                _add(
                    "payment_settled_for_reconstruct",
                    "Payment settled before order reconstruction",
                    "Pending payments must not be reconstructed as settled orders.",
                    "PASS",
                    f"Payment settled ({txn.amount} {txn.currency}).",
                )
            else:
                _add(
                    "payment_settled_for_reconstruct",
                    "Payment settled before order reconstruction",
                    "Pending payments must not be reconstructed as settled orders.",
                    "WARNING",
                    f"Payment status is {txn.payment_status}.",
                    mandatory=False,
                    blocks_approval=False,
                    blocks_execution=False,
                )
        else:
            _add(
                "payment_settled_for_reconstruct",
                "Payment settled before order reconstruction",
                "Applicable only to RECONSTRUCT_ORDER.",
                "NOT APPLICABLE",
                f"Operation type is {rec.operation_type}.",
                mandatory=False,
                blocks_approval=False,
                blocks_execution=False,
            )

        # 5. Currency consistency against existing orders
        existing_orders = OrderRepository(self.db).find_matching_orders(
            txn.provider_transaction_id, txn.merchant_reference, txn.idempotency_key
        )
        if rec.operation_type != "RECONCILE_RECORD":
            if existing_orders and any(o.currency.upper() != txn.currency.upper() for o in existing_orders):
                _add(
                    "order_currency_consistency",
                    "Order & payment currency match",
                    "Currency mismatch blocks automatic recovery.",
                    "FAIL",
                    f"Currency mismatch ({txn.currency} vs {existing_orders[0].currency}).",
                )
            else:
                _add(
                    "order_currency_consistency",
                    "Order & payment currency match",
                    "Currency mismatch blocks automatic recovery.",
                    "PASS",
                    f"Currency consistent ({txn.currency}); {len(existing_orders)} existing order(s).",
                )
        else:
            _add(
                "order_currency_consistency",
                "Order & payment currency match",
                "RECONCILE_RECORD resolves currency mismatches.",
                "NOT APPLICABLE",
                "Operation reconciles existing order currency.",
                mandatory=False,
                blocks_approval=False,
                blocks_execution=False,
            )

        # 6. Refund bounds for RETRY_REFUND
        if rec.operation_type == "RETRY_REFUND":
            from backend.app.models.indian_commerce import RefundRecord

            refund_row = self.db.scalar(
                select(RefundRecord).where(RefundRecord.transaction_id == txn.id)
            )
            if not refund_row:
                _add(
                    "refund_bounds_and_currency",
                    "Refund amount & currency bounds",
                    "Refund must not exceed captured transaction amount.",
                    "NOT CHECKED",
                    "No RefundRecord found in database to verify refund bounds.",
                    mandatory=False,
                    blocks_approval=False,
                    blocks_execution=False,
                )
            elif Decimal(refund_row.refund_amount) > Decimal(txn.amount):
                _add(
                    "refund_bounds_and_currency",
                    "Refund amount & currency bounds",
                    "Refund must not exceed captured transaction amount.",
                    "FAIL",
                    f"Refund {refund_row.refund_amount} exceeds captured {txn.amount}.",
                )
            elif refund_row.currency.upper() != txn.currency.upper():
                _add(
                    "refund_bounds_and_currency",
                    "Refund amount & currency bounds",
                    "Refund currency must match transaction currency.",
                    "FAIL",
                    f"Refund currency {refund_row.currency} != {txn.currency}.",
                )
            else:
                _add(
                    "refund_bounds_and_currency",
                    "Refund amount & currency bounds",
                    "Refund must not exceed captured transaction amount.",
                    "PASS",
                    f"Refund {refund_row.refund_amount} {refund_row.currency} within captured {txn.amount} {txn.currency}.",
                )
        else:
            _add(
                "refund_bounds_and_currency",
                "Refund amount & currency bounds",
                "Applicable only to RETRY_REFUND.",
                "NOT APPLICABLE",
                f"Operation type is {rec.operation_type}.",
                mandatory=False,
                blocks_approval=False,
                blocks_execution=False,
            )

        # 7. AUREN payload integrity checks (reusing exact execution validators)
        is_auren = rec.target == "auren_commerce_api" or txn.data_origin == "AUREN"
        try:
            ev = json.loads(incident.evidence_json or "{}")
        except Exception:
            ev = {}
        envelope = ev.get("auren_envelope") or {}
        payload = envelope.get("payload") or {}

        if is_auren and rec.operation_type == "RECONSTRUCT_ORDER":
            try:
                items, expected_paise = self._validate_auren_reconstruction_items(
                    envelope=envelope, payload=payload, txn=txn
                )
                _add(
                    "auren_reconstruction_payload",
                    "AUREN order reconstruction context",
                    "Original items, quantities, unit prices, and INR total must match captured payment.",
                    "PASS",
                    f"Validated {len(items)} item(s) totaling {expected_paise} paise ({txn.currency}).",
                )
            except AurenClientError as exc:
                _add(
                    "auren_reconstruction_payload",
                    "AUREN order reconstruction context",
                    "Original items, quantities, unit prices, and INR total must match captured payment.",
                    "FAIL",
                    exc.message,
                )
        elif is_auren and rec.operation_type == "RELEASE_INVENTORY":
            try:
                variant_id, qty = self._validate_auren_inventory_release_params(
                    envelope=envelope, payload=payload, txn=txn
                )
                _add(
                    "auren_inventory_release_params",
                    "AUREN inventory release parameters",
                    "Explicit correlated variant_id and positive integer quantity required (no guessed fallbacks).",
                    "PASS",
                    f"Validated variant_id={variant_id}, quantity={qty} for {txn.merchant_reference}.",
                )
            except AurenClientError as exc:
                _add(
                    "auren_inventory_release_params",
                    "AUREN inventory release parameters",
                    "Explicit correlated variant_id and positive integer quantity required (no guessed fallbacks).",
                    "FAIL",
                    exc.message,
                )

        # 8. Backend approval & TTL check (blocks execution, not initial approval)
        if rec.approval_status == "REJECTED":
            _add(
                "approval_recorded_and_valid",
                "Operator authorization valid",
                "Recovery requires active, non-expired backend approval before execution.",
                "FAIL",
                "Recovery was rejected.",
                mandatory=True,
                blocks_approval=True,
                blocks_execution=True,
            )
        elif rec.approval_status != "APPROVED":
            _add(
                "approval_recorded_and_valid",
                "Operator authorization valid",
                "Recovery requires active, non-expired backend approval before execution.",
                "NOT CHECKED",
                "Awaiting operator approval.",
                mandatory=True,
                blocks_approval=False,
                blocks_execution=True,
            )
        elif rec.approval_expires_at:
            expires = rec.approval_expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=now.tzinfo)
            if now > expires:
                _add(
                    "approval_recorded_and_valid",
                    "Operator authorization valid",
                    "Recovery requires active, non-expired backend approval before execution.",
                    "FAIL",
                    "Approval has expired; re-approval is required.",
                    mandatory=True,
                    blocks_approval=False,
                    blocks_execution=True,
                )
            else:
                _add(
                    "approval_recorded_and_valid",
                    "Operator authorization valid",
                    "Recovery requires active, non-expired backend approval before execution.",
                    "PASS",
                    f"Approved by {rec.approver_identity or 'operator'}.",
                    mandatory=True,
                    blocks_approval=False,
                    blocks_execution=True,
                )
        else:
            _add(
                "approval_recorded_and_valid",
                "Operator authorization valid",
                "Recovery requires active, non-expired backend approval before execution.",
                "PASS",
                f"Approved by {rec.approver_identity or 'operator'}.",
                mandatory=True,
                blocks_approval=False,
                blocks_execution=True,
            )

        has_fail = any(c["status"] == "FAIL" for c in checks)
        has_warning = any(c["status"] in ("WARNING", "NOT CHECKED") for c in checks)
        overall_status = "FAIL" if has_fail else ("WARNING" if has_warning else "PASS")
        can_approve = rec.approval_status == "PENDING" and not any(
            c["blocks_approval"] and c["status"] in ("FAIL", "NOT CHECKED") for c in checks
        )
        can_execute = not any(
            c["blocks_execution"] and c["status"] in ("FAIL", "NOT CHECKED") for c in checks
        )

        return {
            "recovery_id": rec.id,
            "operation_type": rec.operation_type,
            "target": rec.target,
            "overall_status": overall_status,
            "can_approve": can_approve,
            "can_execute": can_execute,
            "evaluated_at": now,
            "checks": checks,
        }

    def _execute_auren_recovery(
        self,
        recovery: Recovery,
        incident: Incident,
        txn: Transaction,
        checkpoints: list[str],
        now,
    ) -> None:
        """Dispatch authorized recovery command to AUREN internal APIs without touching AUREN DB."""
        try:
            ev = json.loads(incident.evidence_json or "{}")
        except Exception:
            ev = {}
        envelope = ev.get("auren_envelope") or {}
        payload = envelope.get("payload") or {}

        if recovery.operation_type == "RECONSTRUCT_ORDER":
            items, amount_paise = self._validate_auren_reconstruction_items(
                envelope=envelope,
                payload=payload,
                txn=txn,
            )
            resp = auren_recovery_client.reconstruct_order(
                {
                    "merchant_reference": txn.merchant_reference,
                    "provider_transaction_id": txn.provider_transaction_id,
                    "payment_status": txn.payment_status,
                    "currency": txn.currency,
                    "amount_paise": amount_paise,
                    "items": items,
                    "external_request_id": recovery.id,
                    "correlation_id": txn.correlation_id or txn.merchant_reference,
                },
                idempotency_key=recovery.idempotency_key,
                correlation_id=txn.correlation_id,
            )
            checkpoints.append(f"auren_reconstruct:{resp.get('status')}")
            recovery.execution_result = f"AUREN reconstruct-order: {resp.get('status')} ({resp.get('order_id')})"

        elif recovery.operation_type == "RELEASE_INVENTORY":
            variant_id, quantity = self._validate_auren_inventory_release_params(
                envelope=envelope,
                payload=payload,
                txn=txn,
            )
            resp = auren_recovery_client.release_inventory(
                {
                    "merchant_reference": txn.merchant_reference,
                    "variant_id": variant_id,
                    "quantity": quantity,
                    "external_request_id": recovery.id,
                    "correlation_id": txn.correlation_id or txn.merchant_reference,
                },
                idempotency_key=recovery.idempotency_key,
                correlation_id=txn.correlation_id,
            )
            checkpoints.append(f"auren_release_inventory:{resp.get('status')}")
            recovery.execution_result = f"AUREN release-inventory: {resp.get('status')}"

        elif recovery.operation_type == "RETRY_SHIPMENT":
            resp = auren_recovery_client.retry_shipment(
                {
                    "merchant_reference": txn.merchant_reference,
                    "external_request_id": recovery.id,
                    "correlation_id": txn.correlation_id or txn.merchant_reference,
                },
                idempotency_key=recovery.idempotency_key,
                correlation_id=txn.correlation_id,
            )
            checkpoints.append(f"auren_retry_shipment:{resp.get('status')}")
            recovery.execution_result = f"AUREN retry-shipment: {resp.get('status')}"

        else:
            checkpoints.append("auren_advisory_recorded")
            recovery.execution_result = (
                f"Recorded controlled advisory for {recovery.operation_type}; no AUREN mutation requested."
            )

    def _apply_mutation(
        self,
        recovery: Recovery,
        txn: Transaction,
        existing_orders: list[Order],
        checkpoints: list[str],
        now,
    ) -> None:
        if recovery.operation_type == "RECONSTRUCT_ORDER":
            if not existing_orders:
                new_order = Order(
                    id=f"ord_rec_{txn.id}",
                    merchant_reference=txn.merchant_reference,
                    provider_transaction_id=txn.provider_transaction_id,
                    idempotency_key=recovery.idempotency_key,
                    amount=Decimal(txn.amount),
                    currency=txn.currency,
                    order_status="PAID",
                    created_at=now,
                )
                self.db.add(new_order)
                checkpoints.append(f"order_created:{new_order.id}")

            evt_id = f"evt_rec_{recovery.idempotency_key}"
            if not self.db.scalar(
                select(KafkaEvent).where(KafkaEvent.event_id == evt_id)
            ):
                self.db.add(
                    KafkaEvent(
                        id=f"kfk_{uuid.uuid4().hex[:12]}",
                        topic="order.created",
                        consumer_group="fulfillment-consumer",
                        event_id=evt_id,
                        correlation_id=txn.merchant_reference,
                        transaction_id=txn.id,
                        order_id=f"ord_rec_{txn.id}",
                        status="CONSUMED",
                        lag_count=0,
                        timestamp=now,
                    )
                )
                checkpoints.append(f"kafka_event_published:{evt_id}")

            prior_failed = self.db.scalars(
                select(KafkaEvent).where(
                    KafkaEvent.transaction_id == txn.id,
                    KafkaEvent.status.in_(["FAILED", "LAGGING"]),
                )
            ).all()
            for ev in prior_failed:
                ev.status = "CONSUMED"
                ev.lag_count = 0
                ev.error_detail = None

            recovery.execution_result = (
                f"Reconstructed order ord_rec_{txn.id} and published {evt_id}."
            )

        elif recovery.operation_type == "RECONCILE_RECORD":
            if existing_orders:
                primary = existing_orders[0]
                primary.amount = Decimal(txn.amount)
                primary.currency = txn.currency
                checkpoints.append(f"order_reconciled:{primary.id}")
            recovery.execution_result = "Reconciled order amount and currency to match payment."

        elif recovery.operation_type == "RETRY_DOWNSTREAM":
            lagging = self.db.scalars(
                select(KafkaEvent).where(
                    KafkaEvent.transaction_id == txn.id,
                    KafkaEvent.status.in_(["FAILED", "LAGGING"]),
                )
            ).all()
            for ev in lagging:
                ev.status = "CONSUMED"
                ev.lag_count = 0
                ev.error_detail = None
            checkpoints.append(f"kafka_retried:{len(lagging)}")
            recovery.execution_result = f"Retried {len(lagging)} downstream Kafka event(s)."

        else:
            checkpoints.append("advisory_recorded")
            recovery.execution_result = (
                f"Recorded controlled advisory for {recovery.operation_type}; no external mutation performed."
            )

    def verify(
        self,
        recovery: Recovery | str,
        actor: str = "independent_verifier",
        external_confirmed: bool = False,
    ) -> Recovery:
        """Independently verify DB, amount/currency, duplicates, Kafka, and app health."""
        rec_id = recovery if isinstance(recovery, str) else recovery.id
        recovery = self._lock_recovery(rec_id)
        return self._verify_locked(recovery, actor=actor, external_confirmed=external_confirmed)

    def _verify_locked(
        self,
        recovery: Recovery,
        actor: str = "independent_verifier",
        external_confirmed: bool = False,
    ) -> Recovery:
        # Terminal guard: never regress an already VERIFIED recovery
        if recovery.verification_status == "VERIFIED":
            return recovery

        incident = self.db.get(Incident, recovery.incident_id)
        if not incident:
            raise RecoveryError(404, "Incident not found.")
        txn = self.db.get(Transaction, incident.transaction_id)
        if not txn:
            raise RecoveryError(404, "Transaction not found.")

        if recovery.target == "auren_commerce_api" or txn.data_origin == "AUREN":
            return self._verify_auren_locked(recovery, incident, txn, actor=actor)

        orders = OrderRepository(self.db).find_matching_orders(
            txn.provider_transaction_id, txn.merchant_reference, txn.idempotency_key
        )
        kafka_events = self.db.scalars(
            select(KafkaEvent).where(KafkaEvent.transaction_id == txn.id)
        ).all()

        db_healthy = True
        try:
            self.db.execute(text("SELECT 1"))
        except Exception:
            db_healthy = False

        checks = {
            "payment_state_settled": txn.payment_status == "SUCCEEDED",
            "order_exists": len(orders) >= 1,
            "no_duplicate_orders": len(orders) <= 1,
            "amount_currency_consistent": (
                len(orders) >= 1
                and Decimal(orders[0].amount) == Decimal(txn.amount)
                and orders[0].currency.upper() == txn.currency.upper()
            ),
            "kafka_event_published": any(
                e.status in ("PUBLISHED", "CONSUMED") for e in kafka_events
            ),
            "consumer_processed": (
                len(kafka_events) > 0
                and all(e.status == "CONSUMED" and e.lag_count == 0 for e in kafka_events)
            ),
            "application_health": db_healthy,
        }

        if recovery.execution_status == "FAILED":
            outcome = "FAILED"
        elif recovery.operation_type in ("RECOMMEND_REFUND", "MONITOR_PENDING") and not external_confirmed:
            outcome = "AWAITING_EXTERNAL_CONFIRMATION"
        elif all(checks.values()):
            outcome = "VERIFIED"
            incident.status = "RESOLVED"
        elif checks["order_exists"] and checks["amount_currency_consistent"]:
            outcome = "PARTIALLY_VERIFIED"
        else:
            outcome = "FAILED"

        recovery.verification_status = outcome
        recovery.updated_at = utc_now()
        incident.updated_at = utc_now()

        self.db.add(
            AuditLog(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                incident_id=incident.id,
                actor=actor,
                action="INDEPENDENT_VERIFICATION",
                details_json=json.dumps({"outcome": outcome, "checks": checks}),
                created_at=utc_now(),
            )
        )
        self._emit_recovery_outbox(recovery, "RECOVERY_VERIFIED", transaction_id=txn.id)
        metrics.inc(
            "recon_recoveries_verified_total",
            labels={"operation_type": recovery.operation_type, "status": recovery.verification_status},
        )
        log_operational_event(
            service="recon.recovery_executor",
            event="recovery_verified",
            correlation_id=txn.correlation_id or txn.merchant_reference,
            incident_id=recovery.incident_id,
            outcome=recovery.verification_status,
            details={"operation_type": recovery.operation_type},
        )
        self.db.commit()
        self.db.refresh(recovery)
        return recovery

    def _verify_auren_locked(
        self,
        recovery: Recovery,
        incident: Incident,
        txn: Transaction,
        *,
        actor: str,
    ) -> Recovery:
        try:
            auren_state = auren_recovery_client.verify_order(
                txn.merchant_reference, correlation_id=txn.correlation_id
            )
        except AurenClientError as exc:
            recovery.verification_status = "AWAITING_EXTERNAL_CONFIRMATION"
            recovery.updated_at = utc_now()
            self.db.add(
                AuditLog(
                    id=f"aud_{uuid.uuid4().hex[:12]}",
                    incident_id=incident.id,
                    actor=actor,
                    action="INDEPENDENT_VERIFICATION_DEFERRED",
                    details_json=json.dumps({"error": exc.message}),
                    created_at=utc_now(),
                )
            )
            self.db.commit()
            self.db.refresh(recovery)
            return recovery

        checks = {
            "auren_order_exists": bool(auren_state.get("order_exists")),
            "auren_currency_inr": str(auren_state.get("currency", "INR")).upper() == "INR",
        }
        expected_paise = int(Decimal(txn.amount) * 100)
        if auren_state.get("order_exists"):
            checks["auren_amount_matches"] = int(auren_state.get("total_paise", -1)) == expected_paise
            checks["auren_order_status"] = auren_state.get("order_status")

        if recovery.execution_status == "FAILED":
            outcome = "FAILED"
        elif recovery.operation_type == "RECONSTRUCT_ORDER":
            if checks["auren_order_exists"] and checks.get("auren_amount_matches"):
                outcome = "VERIFIED"
                recovery.execution_status = "COMPLETED"
                incident.status = "RESOLVED"
            else:
                outcome = "FAILED"
        elif recovery.operation_type == "RETRY_SHIPMENT":
            if checks["auren_order_exists"] and auren_state.get("order_status") in ("SHIPPED", "DELIVERED"):
                outcome = "VERIFIED"
                recovery.execution_status = "COMPLETED"
                incident.status = "RESOLVED"
            else:
                outcome = "FAILED"
        elif recovery.operation_type in ("RELEASE_INVENTORY", "NOTIFY_OR_CLOSE"):
            if not checks["auren_order_exists"]:
                outcome = "VERIFIED"
                recovery.execution_status = "COMPLETED"
                incident.status = "RESOLVED"
            else:
                outcome = "FAILED"
        else:
            outcome = "VERIFIED" if recovery.execution_status == "COMPLETED" else "FAILED"

        recovery.verification_status = outcome
        recovery.updated_at = utc_now()
        incident.updated_at = utc_now()
        self.db.add(
            AuditLog(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                incident_id=incident.id,
                actor=actor,
                action="INDEPENDENT_VERIFICATION",
                details_json=json.dumps({"outcome": outcome, "auren_state": auren_state, "checks": checks}),
                created_at=utc_now(),
            )
        )
        self._emit_recovery_outbox(recovery, "RECOVERY_VERIFIED", transaction_id=txn.id)
        metrics.inc(
            "recon_recoveries_verified_total",
            labels={"operation_type": recovery.operation_type, "status": recovery.verification_status},
        )
        log_operational_event(
            service="recon.recovery_executor",
            event="recovery_verified",
            correlation_id=txn.correlation_id or txn.merchant_reference,
            incident_id=recovery.incident_id,
            outcome=recovery.verification_status,
            details={"operation_type": recovery.operation_type},
        )
        self.db.commit()
        self.db.refresh(recovery)
        return recovery
