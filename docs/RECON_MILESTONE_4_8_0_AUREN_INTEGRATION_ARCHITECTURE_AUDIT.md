# RECON — Milestone 4.8.0: AUREN ↔ RECON Integration Architecture Audit

**Date:** 2026-12-19  
**Repositories Audited (READ-ONLY):**
- **AUREN:** `/Users/arun/Documents/Projects/AUREN - ECommerce`
- **RECON:** `/Users/arun/Documents/E-Commerce Recovery Agent`

**Recommendation:** **CONDITIONAL GO** — Core transactional outbox, Kafka event projection, ADK investigation, human-approved idempotent recovery (`reconstruct-order`, `release-inventory`, `retry-shipment`), and independent `verify/{merchant_reference}` are **IMPLEMENTED** and database-isolated. Proceed to live cross-stack integration after resolving the remaining event-contract gaps (`payment.pending`, `order.cancelled`, `refund.*`), PII-in-email defaults, and multi-service Podman network wiring.

---

## 1. Executive Summary

AUREN and RECON already share a clean, decoupled distributed-systems boundary:
- **AUREN** is the authoritative system of record for customers, catalog, cart, checkout, orders, inventory, and simulated payments (`backend/app/commerce/`). It writes business mutations and `CommerceOutboxEvent` records atomically, publishes to Apache Kafka (`recon.transactions.events`, `recon.orders.events`), and exposes authenticated `/api/v1/internal/recovery/*` endpoints.
- **RECON** never writes directly to AUREN's database. It consumes Kafka events via `ReconKafkaConsumerManager`, projects external state via `project_auren_event()` (`data_origin="AUREN"`), runs `ReconciliationEngine` + Google ADK multi-agent investigation (`InvestigationOrchestrator`), enforces RBAC human approval (`RecoveryExecutor`), calls `AurenRecoveryClient`, and independently verifies state via `GET /api/v1/internal/recovery/verify/{merchant_reference}`.
- **Key Caveat**: AUREN payment processing is **SIMULATED** (`payment_status="SIMULATED"` / `"SIMULATED_PAID"`, `payload.simulate_payment` in `order_service.py`) — not a live payment gateway integration.

---

## 2. Actual Architecture & Implementation Inventory

### A. AUREN Inventory (`backend/app/commerce/`)

| Capability | Status | File & Symbols | Notes |
|---|---|---|---|
| **Customer, Catalog, Cart, Order Models** | **IMPLEMENTED** | `models/order.py` (`Order`, `OrderItem`), `models/customer.py`, `models/catalog.py`, `models/cart.py`, `models/outbox.py` (`CommerceOutboxEvent`, `InternalRecoveryRecord`) | All monetary values stored as integer paise (`subtotal_paise`, `shipping_paise`, `tax_paise`, `total_paise`, `unit_price_paise`, `line_total_paise`) with `INR` currency. |
| **Checkout & Order Lifecycle** | **IMPLEMENTED** | `services/order_service.py`, `routers/checkout.py` | Atomic async SQLAlchemy session; supports `demo_fault` (`payment_failed`, `order_creation_failed`). |
| **Payment Processing** | **PARTIALLY IMPLEMENTED (SIMULATED)** | `services/order_service.py` (lines 447–478, 609–650) | Simulated payment toggle (`simulate_payment`); no live PSP/Razorpay/UPI webhook integration. |
| **Transactional Outbox & Kafka Publisher** | **IMPLEMENTED** | `services/outbox_service.py` (`enqueue_outbox_event`, `build_recon_envelope`, `AurenKafkaOutboxPublisher`) | Supports `payment.succeeded`, `payment.failed`, `order.created`, `inventory.reservation_failed`, `shipment.creation_failed`. |
| **Internal Recovery & Verification APIs** | **IMPLEMENTED** | `routers/internal_recovery.py` (`/api/v1/internal/recovery/{reconstruct-order,release-inventory,retry-shipment,verify/{merchant_reference}}`) | Enforces `X-Service-Token` (`hmac.compare_digest`), `X-Idempotency-Key` (`InternalRecoveryRecord`), `INR` parity, and emits `order.created` on reconstruction. |
| **Refund / Cancellation Recovery APIs** | **NOT IMPLEMENTED** | — | No `/internal/recovery/refund` or `/internal/recovery/cancel-order` endpoint exists yet. |

### B. RECON Inventory (`backend/app/`)

| Capability | Status | File & Symbols | Notes |
|---|---|---|---|
| **Kafka Consumers & Idempotency** | **IMPLEMENTED** | `services/kafka_consumer.py` (`ReconKafkaConsumerManager`, `validate_event_envelope`) | 3 consumer groups (`recon-incident-investigation`, `recon-analytics`, `recon-notifications`), `enable_auto_commit=False`, `(consumer_group, event_id)` deduplication, DLQ routing. |
| **AUREN Event Projection** | **IMPLEMENTED** | `services/auren_projector.py` (`is_auren_envelope`, `project_auren_event`, `_record_contradictory_payment_evidence`) | Handles `payment.succeeded`, `payment.failed`, `order.created`, `inventory.reservation_failed`, `shipment.creation_failed`; monotonic state rules (`PENDING` -> terminal; terminal conflict -> `PAYMENT_STATE_CONTRADICTION`). |
| **Reconciliation, ADK & Recovery Safety** | **IMPLEMENTED** | `services/reconciliation_engine.py`, `agents/orchestrator.py`, `services/recovery_executor.py` | Google ADK `Runner` + 5 specialists + MCP + RAG; `RecoveryExecutor` blocks unapproved, refunded, or currency-mismatched mutations and protects `VERIFIED` terminal state. |
| **Authenticated AUREN Client** | **IMPLEMENTED** | `services/auren_client.py` (`AurenRecoveryClient`) | Calls `reconstruct_order`, `release_inventory`, `retry_shipment`, and `verify_order` with `X-Service-Token`, `X-Idempotency-Key`, and `X-Correlation-ID`. |

---

## 3. Current Integration Gaps

1. **Missing Event Types**: Neither AUREN (`SUPPORTED_EVENT_TYPES` in `outbox_service.py`) nor RECON (`project_auren_event` in `auren_projector.py`) implements `payment.initiated`, `payment.pending`, `order.creation_failed`, `order.cancelled`, `inventory.reserved`, `inventory.released`, `refund.initiated`, `refund.completed`, or `refund.failed`.
2. **Missing Refund & Cancellation Recovery Endpoints**: AUREN lacks internal endpoints for order cancellation and idempotent refund execution.
3. **Static Service Token**: Both systems rely on a single static `X-Service-Token` (`RECON_SERVICE_TOKEN` / `RECON_AUREN_SERVICE_TOKEN`) without key-ID rotation or mTLS.
4. **Live Cross-Stack Wiring**: AUREN and RECON have not yet been run together on a shared Podman network with live end-to-end event flow.

---

## 4. Event Contract Proposal (Envelope `schema_version: "1.0"`)

**Standard Envelope Fields (All Events):**
`event_id` (UUID), `event_version` (`"1.0"`), `event_type`, `occurred_at` (UTC ISO8601), `producer` (`"AUREN"`), `aggregate_type`, `aggregate_id`, `merchant_reference`, `correlation_id`, `currency` (`"INR"`), `amount_paise` (int >= 0), `payload` (object).  
**PII Minimisation Rule:** Kafka payloads MUST NOT contain customer email, phone, street address, or payment instrument tokens (`email`, `shipping_address_json` stay inside AUREN's DB).

| Event Type | Status | Topic | Required Payload Fields |
|---|---|---|---|
| `payment.initiated` | **PROPOSED** | `recon.transactions.events` | `provider_transaction_id`, `payment_status="INITIATED"`, `payment_method` |
| `payment.pending` | **PROPOSED** | `recon.transactions.events` | `provider_transaction_id`, `payment_status="PENDING"`, `reason` |
| `payment.succeeded` | **IMPLEMENTED** | `recon.transactions.events` | `provider_transaction_id`, `payment_status="SUCCEEDED"`, `items` (when order creation fails: `variant_id`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`) |
| `payment.failed` | **IMPLEMENTED** | `recon.transactions.events` | `provider_transaction_id`, `payment_status="FAILED"`, `reason` |
| `order.created` | **IMPLEMENTED** | `recon.orders.events` | `order_id`, `provider_transaction_id`, `order_status`, `items_count` |
| `order.creation_failed` | **PROPOSED** | `recon.orders.events` | `provider_transaction_id`, `reason`, `items` (`variant_id`, `quantity`, `unit_price_paise`, `line_total_paise`, `currency`) |
| `order.cancelled` | **PROPOSED** | `recon.orders.events` | `order_id`, `order_status="CANCELLED"`, `reason` |
| `inventory.reserved` | **PROPOSED** | `recon.orders.events` | `variant_id`, `quantity`, `reservation_id` |
| `inventory.released` | **PROPOSED** | `recon.orders.events` | `variant_id`, `quantity`, `reason` |
| `refund.initiated` | **PROPOSED** | `recon.transactions.events` | `refund_id`, `provider_transaction_id`, `order_id`, `refund_amount_paise`, `status="INITIATED"` |
| `refund.completed` | **PROPOSED** | `recon.transactions.events` | `refund_id`, `provider_transaction_id`, `order_id`, `refund_amount_paise`, `status="SUCCEEDED"` |
| `refund.failed` | **PROPOSED** | `recon.transactions.events` | `refund_id`, `provider_transaction_id`, `order_id`, `refund_amount_paise`, `status="FAILED"`, `reason` |

*(Existing implemented events `inventory.reservation_failed` and `shipment.creation_failed` remain supported on `recon.orders.events`.)*

---

## 5. End-to-End Integration Sequence

```mermaid
sequenceDiagram
    participant U as Customer / Checkout
    participant A as AUREN (Commerce + Outbox)
    participant K as Apache Kafka
    participant R as RECON (Consumer + ADK + Executor)
    participant H as Human Approver

    U->>A: Checkout / Commerce Operation
    A->>A: Commit Mutation + CommerceOutboxEvent (Atomic)
    A->>K: Publish Event (Ack-Gated)
    K->>R: Consume & Deduplicate (consumer_group, event_id)
    R->>R: Project State + Reconcile
    R->>R: Google ADK Investigation (MCP + RAG + Fallback)
    R->>H: Propose Recovery (PENDING Approval)
    H->>R: Approve Recovery (RBAC + CSRF)
    R->>A: POST /api/v1/internal/recovery/* (X-Service-Token, X-Idempotency-Key)
    A->>A: Validate & Execute Idempotently + Enqueue Outcome Event
    A-->>R: Operation Result
    R->>A: GET /api/v1/internal/recovery/verify/{merchant_reference}
    R->>R: Mark VERIFIED (Terminal) & Close Incident
```

---

## 6. Recovery API Contract Summary

| Endpoint | Status | Purpose & Idempotency |
|---|---|---|
| `POST /api/v1/internal/recovery/reconstruct-order` | **IMPLEMENTED** | Reconstructs missing order from validated `items` + `SUCCEEDED` payment + `INR`; emits `order.created`. |
| `POST /api/v1/internal/recovery/release-inventory` | **IMPLEMENTED** | Releases stuck inventory reservation idempotently via `InternalRecoveryRecord`. |
| `POST /api/v1/internal/recovery/retry-shipment` | **IMPLEMENTED** | Retries failed shipment on paid orders; returns `ALREADY_SHIPPED` if already shipped. |
| `GET /api/v1/internal/recovery/verify/{merchant_reference}` | **IMPLEMENTED** | Read-only authoritative order/payment/fulfilment verification. |
| `POST /api/v1/internal/recovery/cancel-order` | **PROPOSED** | Idempotent order cancellation with `order.cancelled` outbox emission. |
| `POST /api/v1/internal/recovery/refund` | **PROPOSED** | Idempotent refund capped at `total_paise`, emitting `refund.initiated`/`refund.completed`/`refund.failed`. |
| `GET /api/v1/internal/recovery/payment/{provider_transaction_id}` | **PROPOSED** | Read-only authoritative payment status lookup for resolving `PAYMENT_STATE_CONTRADICTION`. |

---

## 7. Security & Failure-Mode Assessment

- **Duplicate / Out-of-Order Events**: Handled by RECON's `(consumer_group, event_id)` unique constraint, `order.created`-before-payment `PENDING` placeholder, and monotonic payment transitions.
- **Kafka Outage / Consumer Restart**: Transactional outbox retains `PENDING`/`CLAIMED` events in PostgreSQL; `enable_auto_commit=False` commits Kafka offsets only after DB commit.
- **Recovery Timeouts & Uncertain Outcomes**: `AurenTimeoutError` keeps RECON recovery in `PENDING_CONFIRMATION` / `RETRYABLE` rather than guessing failure; retries reuse the exact `idempotency_key` (`InternalRecoveryRecord`).
- **Financial Safety**: `PAYMENT_STATE_CONTRADICTION` blocks auto-recovery; `REFUNDED` transactions cannot be recovered as paid orders; `INR` mismatch blocks execution.
- **PII & Secret Protection**: `RECON_AUREN_SERVICE_TOKEN` is required (`>= 16` chars) and `https://` enforced in `PRODUCTION`. `ReconstructOrderIn.email` defaults to `"recovery@auren.internal"` to avoid requiring customer PII in RECON.

---

## 8. Implementation Roadmap & Acceptance Criteria

1. **Milestone 4.8.1 — Contract & Endpoint Parity**: Add `payment.pending`, `order.creation_failed`, `order.cancelled`, and `refund.*` to AUREN `outbox_service.py` and RECON `auren_projector.py`; implement `/internal/recovery/refund`, `/cancel-order`, and `/payment/{id}` in AUREN.
2. **Milestone 4.8.2 — Live Cross-Stack Podman Integration**: Connect AUREN and RECON containers on a shared Podman network (`kafka:9092`), run all 12 event types + fault-injected checkout -> ADK investigation -> human approval -> AUREN recovery -> independent verification, and verify zero PII in Kafka/logs.
3. **Explicit Blockers**:
   - Real PSP integration is out of scope (AUREN payment simulation remains clearly labelled `SIMULATED`).
   - Live OpenRouter AI investigations remain gated by free-tier daily quota (`50 RPD`) unless a higher-quota key is provided.

---

## 9. Final Verdict: **CONDITIONAL GO**
Proceed to Milestone 4.8.1/4.8.2 implementation; the core distributed boundary, outbox, Kafka idempotency, ADK investigation, and recovery safety invariants are already **IMPLEMENTED** and verified.
