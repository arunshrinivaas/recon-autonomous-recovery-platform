from datetime import datetime
from pydantic import BaseModel, ConfigDict

from backend.app.schemas.transaction import TransactionOut


class PrecheckItemOut(BaseModel):
    check_id: str
    name: str
    description: str
    status: str  # PASS | FAIL | WARNING | NOT CHECKED | NOT APPLICABLE
    reason: str
    mandatory: bool
    blocks_approval: bool
    blocks_execution: bool


class RecoveryPrecheckSummaryOut(BaseModel):
    recovery_id: str
    operation_type: str
    target: str
    overall_status: str  # PASS | FAIL | WARNING
    can_approve: bool
    can_execute: bool
    evaluated_at: datetime
    checks: list[PrecheckItemOut]


class RecoveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    incident_id: str
    transaction_id: str | None = None
    merchant_reference: str | None = None
    idempotency_key: str
    proposed_action: str
    operation_type: str
    target: str
    reason: str
    expected_result: str
    risk: str
    compensation_strategy: str
    required_permission: str
    approver_identity: str | None
    approved_at: datetime | None
    approval_expires_at: datetime | None
    approval_status: str
    execution_status: str
    verification_status: str
    execution_result: str | None
    checkpoint_json: str | None = None
    before_state_json: str | None = None
    after_state_json: str | None = None
    prechecks: RecoveryPrecheckSummaryOut | None = None
    created_at: datetime
    updated_at: datetime


class DashboardMetricsOut(BaseModel):
    transactions_monitored: int
    transactions_requiring_attention: int
    recoveries_awaiting_approval: int
    successfully_recovered_transactions: int
    healthy_transactions: int = 0
    detected_anomalies: int = 0
    open_incidents: int = 0
    investigations_completed: int = 0
    executed_recoveries: int = 0
    verified_recoveries: int = 0
    severity_distribution: dict[str, int] = {}
    synthetic_profile: dict[str, str | int | None] = {}


class DashboardSummaryOut(BaseModel):
    environment: str
    metrics: DashboardMetricsOut
    requires_attention: list[TransactionOut]
    recent_activity: list[RecoveryOut]
