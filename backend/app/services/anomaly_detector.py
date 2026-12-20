from dataclasses import dataclass
from decimal import Decimal

from backend.app.models.transaction import Transaction
from backend.app.services.transaction_matcher import MatchResult

SUCCESS_STATUSES = {"SUCCEEDED", "CAPTURED", "PAID"}
PENDING_STATUSES = {"PENDING", "PROCESSING", "AUTHORIZED"}
FAILED_STATUSES = {"FAILED", "CANCELLED", "VOIDED"}


@dataclass(frozen=True)
class DetectedAnomaly:
    incident_type: str
    severity: str
    description: str


class AnomalyDetector:
    """Deterministic anomaly classification for reconciled transactions."""

    def detect(self, transaction: Transaction, match: MatchResult) -> list[DetectedAnomaly]:
        anomalies: list[DetectedAnomaly] = []
        status_upper = transaction.payment_status.upper()

        # 1. Duplicate references (either multiple transactions or multiple orders on same merchant_reference)
        if match.duplicate_transaction_count > 1:
            anomalies.append(
                DetectedAnomaly(
                    incident_type="DUPLICATE_REFERENCE",
                    severity="HIGH",
                    description=(
                        f"Duplicate transaction references detected ({match.duplicate_transaction_count} "
                        f"transactions share merchant reference {transaction.merchant_reference})."
                    ),
                )
            )
        elif match.duplicate_order_count > 1:
            anomalies.append(
                DetectedAnomaly(
                    incident_type="DUPLICATE_REFERENCE",
                    severity="HIGH",
                    description=(
                        f"Duplicate order references detected ({match.duplicate_order_count} "
                        f"orders share merchant reference {transaction.merchant_reference})."
                    ),
                )
            )

        # 2. Payment state checks
        if status_upper in PENDING_STATUSES:
            anomalies.append(
                DetectedAnomaly(
                    incident_type="PENDING_PAYMENT",
                    severity="MEDIUM",
                    description=(
                        f"Payment {transaction.provider_transaction_id} is in {transaction.payment_status} state"
                        + (" with no corresponding order." if not match.matched_orders else ".")
                    ),
                )
            )
        elif status_upper in FAILED_STATUSES or status_upper not in SUCCESS_STATUSES:
            anomalies.append(
                DetectedAnomaly(
                    incident_type="UNKNOWN_STATE",
                    severity="HIGH" if status_upper in FAILED_STATUSES else "MEDIUM",
                    description=(
                        f"Payment {transaction.provider_transaction_id} has non-settled or conflicting "
                        f"status '{transaction.payment_status}'."
                    ),
                )
            )
        elif status_upper in SUCCESS_STATUSES and not match.matched_orders:
            anomalies.append(
                DetectedAnomaly(
                    incident_type="MISSING_ORDER",
                    severity="HIGH",
                    description=(
                        f"Successful payment {transaction.provider_transaction_id} "
                        f"({Decimal(transaction.amount):.2f} {transaction.currency}) has no corresponding order record."
                    ),
                )
            )

        # 3. Amount & currency consistency checks against matched order
        if match.matched_orders:
            primary_order = match.matched_orders[0]
            if match.currency_matches is False:
                anomalies.append(
                    DetectedAnomaly(
                        incident_type="CURRENCY_MISMATCH",
                        severity="HIGH",
                        description=(
                            f"Currency mismatch: payment is {transaction.currency} "
                            f"but order {primary_order.id} is {primary_order.currency}."
                        ),
                    )
                )
            if match.amount_matches is False:
                anomalies.append(
                    DetectedAnomaly(
                        incident_type="AMOUNT_MISMATCH",
                        severity="HIGH",
                        description=(
                            f"Amount mismatch: payment is {Decimal(transaction.amount):.2f} {transaction.currency} "
                            f"but order {primary_order.id} is {Decimal(primary_order.amount):.2f} {primary_order.currency}."
                        ),
                    )
                )

        return anomalies
