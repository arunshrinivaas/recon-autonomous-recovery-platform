# RECON — Autonomous Recovery Platform

RECON (`recon-autonomous-recovery-platform`) is an event-driven, human-in-the-loop autonomous incident detection, root-cause investigation, and bounded recovery platform for e-commerce operations. It integrates natively with the **AUREN Commerce Platform** (`auren-commerce-platform`) over canonical Kafka domain events and HMAC-authenticated recovery APIs.

## Core Capabilities

- **Event-Driven Incident Detection**: Consumes canonical commerce events (`auren.commerce.event.v1`), projects order/payment/shipment state idempotently, and applies grace periods to avoid false positives during normal processing delays.
- **Multi-Agent Investigation & Causal RCA**: Uses Google ADK orchestration (`backend/app/agents/orchestrator.py`), MCP tool servers (`ops_server.py`, `rag_server.py`), and a deterministic fallback mode when external LLM routing is disabled (`RECON_LLM_ROUTING_ENABLED=false`).
- **Human-in-the-Loop Approval Gate**: Proposes bounded, schema-validated recovery plans (`retry_shipment`, `reconcile_payment`, etc.) that require explicit operator approval before execution.
- **Bounded & Idempotent Execution**: Executes approved recovery actions against AUREN's `/api/v1/internal/recovery/*` endpoints with HMAC-SHA256 signatures, service tokens, and idempotency keys.
- **Independent Post-Execution Verification**: Re-verifies downstream state via Kafka projection (`shipment.retried`) and AUREN read-only diagnostics before marking incidents `RESOLVED`.
- **Operations Console**: React + TypeScript + Vite dashboard (`src/`) for incident triage, root-cause evidence inspection, approval workflows, and live transaction projection monitoring.

## Architecture Overview

```mermaid
flowchart LR
    AUREN["AUREN Commerce Platform"] -->|"Kafka Events (auren.commerce.events.v1)"| Worker["RECON Kafka Worker"]
    Worker --> DB["RECON DB (SQLite / PostgreSQL)"]
    Worker --> Detector["Incident Detector (Grace-Period Aware)"]
    Detector --> Orchestrator["ADK Investigation & RCA Engine"]
    Orchestrator --> MCP["MCP Ops & RAG Servers"]
    Orchestrator --> Plan["Bounded Recovery Plan"]
    Plan -->|"Requires Approval"| Operator["Operator Console (React / Vite)"]
    Operator -->|"Approved"| Executor["Bounded Recovery Executor"]
    Executor -->|"HMAC + Service Token"| AUREN
    AUREN -->|"shipment.retried"| Worker
    Worker --> Verifier["Independent State Verifier"]
```

## Quick Start (Local Development)

### Prerequisites
- Python 3.12+
- Node.js 20+
- Optional: Podman / Docker Compose (`compose.yaml`) for PostgreSQL + Redpanda/Kafka

### 1. Backend API
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env
# Configure DATABASE_URL, AUTH_SECRET_KEY, and optional AUREN/Kafka settings in .env
uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```

### 2. Frontend Operations Console
```bash
npm install
npm run dev
```

### 3. Containerized Stack (Podman / Docker)
```bash
cp .env.podman.example .env.podman.local
podman compose up --build
```

## Verified Status & Limitations

- **Deployment Parity & Acceptance**: `ACCEPTED_WITH_LIMITATIONS` (`docs/FINAL_E2E_ACCEPTANCE_REPORT.md`, `docs/FINAL_E2E_ACCEPTANCE_RESULTS.json`).
- **Observed Test Results**:
  - Integration, lifecycle & security suite: **28 passed, 4 skipped**
  - PostgreSQL concurrency-isolated suite: **4 passed, 0 failed**
  - Live Podman `shipment.retried` E2E recovery lifecycle: **PASSED** (`COMPLETED` -> `VERIFIED` -> `RESOLVED`, `consumer_lag_after: 0`)
- **LLM Fallback Mode**: In the validated Podman deployment, `RECON_LLM_ROUTING_ENABLED=false` (no external `OPENROUTER_API_KEY` or `GEMINI_API_KEY` configured), so RECON operates in **deterministic fallback** mode.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Agent Architecture](docs/AGENT_ARCHITECTURE.md)
- [Incident Lifecycle](docs/INCIDENT_LIFECYCLE.md)
- [Root Cause Analysis](docs/ROOT_CAUSE_ANALYSIS.md)
- [Recovery Execution](docs/RECOVERY_EXECUTION.md)
- [Human Approval & Security](docs/HUMAN_APPROVAL_AND_SECURITY.md)
- [Kafka Architecture](docs/KAFKA_ARCHITECTURE.md)
- [Database Schema](docs/DATABASE_SCHEMA.md)
- [API Reference](docs/API_REFERENCE.md)
- [AUREN Integration](docs/AUREN_INTEGRATION.md)
- [Deployment Guide](docs/DEPLOYMENT.md)
- [Testing](docs/TESTING.md)
- [Performance](docs/PERFORMANCE.md)
- [Known Limitations](docs/KNOWN_LIMITATIONS.md)
- [Roadmap](docs/ROADMAP.md)
