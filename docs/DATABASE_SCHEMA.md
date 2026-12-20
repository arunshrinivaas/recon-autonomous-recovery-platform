# Database Schema

RECON uses **SQLAlchemy** with **Alembic** migrations (`alembic.ini`) supporting both **SQLite** (local standalone) and **PostgreSQL** (integrated Podman/Docker concurrency mode).

## Core Tables

- `transactions`: Projected order/payment/shipment state keyed by `merchant_reference` / `order_number` and `correlation_id`.
- `processed_events`: Idempotency log of consumed `event_id`s and Kafka offsets.
- `incidents`: Detected operational anomalies with `status` (`DETECTED`, `INVESTIGATING`, `PLAN_PROPOSED`, `RESOLVED`), severity, and root-cause evidence.
- `recovery_actions`: Proposed and executed remediations (`recovery_id`, `action_type`, `idempotency_key`, `execution_status`, `verification_status`, `approved_by`).
- `users`: Operator accounts and role assignments for console authentication.

## Entity Relationship Overview

```mermaid
erDiagram
    TRANSACTIONS ||--o{ INCIDENTS : triggers
    INCIDENTS ||--o{ RECOVERY_ACTIONS : proposes
    USERS ||--o{ RECOVERY_ACTIONS : approves
    TRANSACTIONS ||--o{ PROCESSED_EVENTS : projected_from
```
