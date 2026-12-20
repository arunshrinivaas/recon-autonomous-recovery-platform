from datetime import datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict


class OrderSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    merchant_reference: str
    provider_transaction_id: str | None
    amount: Decimal
    currency: str
    order_status: str
    created_at: datetime


class IncidentBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    incident_type: str
    severity: str
    status: str
    description: str
    detected_at: datetime


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider_transaction_id: str
    merchant_reference: str
    idempotency_key: str | None
    amount: Decimal
    currency: str
    payment_status: str
    order_status: str = "MISSING"
    issue_type: str = "None"
    incident_status: str = "RECONCILED"
    data_origin: str = "SYNTHETIC"
    created_at: datetime
    updated_at: datetime


class TransactionDetailOut(TransactionOut):
    matched_orders: list[OrderSummary]
    incidents: list[IncidentBrief]
    reconciliation_evidence: dict


class TransactionListOut(BaseModel):
    items: list[TransactionOut]
    total: int
    limit: int
    offset: int


class ScanResponse(BaseModel):
    transactions_scanned: int
    discrepancies_found: int
    incidents_created: int
    incidents_existing: int


class HealthResponse(BaseModel):
    status: Literal["ok"]
    environment: str
    database: Literal["connected"]
