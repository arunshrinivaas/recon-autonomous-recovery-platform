# RECON System Architecture

RECON is a decoupled, event-driven autonomous recovery platform designed to monitor e-commerce order lifecycles, investigate operational failures, propose bounded recovery plans, and execute operator-approved remediations against external commerce systems like AUREN.

## High-Level System Architecture

```mermaid
flowchart TB
    subgraph External["External Commerce (AUREN)"]
        AUREN_Outbox["AUREN Outbox"]
        AUREN_API["AUREN Internal Recovery API"]
    end

    subgraph Messaging["Event Streaming"]
        Kafka["Kafka / Redpanda (auren.commerce.events.v1)"]
        DLQ["Dead-Letter Topic"]
    end

    subgraph RECON_Core["RECON Platform"]
        Worker["RECON Kafka Worker (worker.py)"]
        API["FastAPI Control Plane (main.py)"]
        DB["RECON Database (PostgreSQL / SQLite)"]
        Detector["Grace-Period Incident Detector"]
        Orchestrator["ADK Investigation & RCA Orchestrator"]
        MCP["MCP Ops & RAG Servers"]
        Executor["Bounded Recovery Executor"]
        Verifier["Independent State Verifier"]
    end

    subgraph UI["Operations Console"]
        Console["React + TypeScript + Vite Dashboard"]
    end

    AUREN_Outbox --> Kafka
    Kafka --> Worker
    Worker -->|"Poison / Unrecoverable"| DLQ
    Worker --> DB
    Worker --> Detector
    Detector --> Orchestrator
    Orchestrator --> MCP
    Orchestrator -->|"Propose Plan"| API
    Console <-->|"JWT / Operator API"| API
    API -->|"Approved Action"| Executor
    Executor -->|"HMAC + Service Token + Idempotency Key"| AUREN_API
    AUREN_API -->|"Emits Recovery Event"| AUREN_Outbox
    Worker --> Verifier
    Verifier --> DB
```

## Service Boundaries

- **Separate Database Ownership**: RECON maintains its own SQLite/PostgreSQL database (`recon.db` or PostgreSQL) and never shares direct database tables with AUREN.
- **Event Projection**: Domain events from AUREN are projected into RECON's transaction and incident tables idempotently.
- **Bounded Control Plane**: All mutations to AUREN happen exclusively through signed, allowlisted HTTP endpoints under `/api/v1/internal/recovery/*`.
