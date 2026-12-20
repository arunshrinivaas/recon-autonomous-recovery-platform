# Changelog

All notable milestones for **RECON (`recon-autonomous-recovery-platform`)** are summarized below.

## [Integrated Acceptance & Deployment Parity] — 2026-12-20
- **Shipment Retry Lifecycle**: Added `shipment.retried` Kafka event projection, incident correlation, and automated `RESOLVED` transition upon independent verification.
- **Podman Deployment Parity**: Rebuilt and verified `recon-api` and `recon-worker` images alongside AUREN (`ACCEPTED_WITH_LIMITATIONS` with deterministic LLM fallback active when `RECON_LLM_ROUTING_ENABLED=false`).
- **Hardening & Concurrency**: Verified PostgreSQL row-level locking/concurrency recovery safety (`4 passed, 0 failed`) and core backend integration/security suite (`28 passed, 4 skipped`).

## [Previous Milestones]
- **4.8.x — AUREN Integration**: Canonical `auren.commerce.event.v1` contract, live consumer projection, and cross-system recovery lifecycle.
- **4.7.x — Operational Readiness**: Security hardening, observability, and Podman compose stack.
- **4.0–4.6 — Agentic & MCP Foundation**: Google ADK orchestrator, MCP Ops & RAG servers, multi-provider AI gateway with deterministic fallback.
- **5.7.x — Database & Kafka Hardening**: Alembic migrations, transactional state projection, consumer idempotency, and dead-letter handling.
