# Human Approval & Security

RECON is built around a **human-in-the-loop execution boundary**: investigation and planning are automated, while state-mutating recovery execution is gated behind explicit operator authorization and cryptographic service authentication.

## Human Approval & Execution Boundary

```mermaid
flowchart LR
    Agent["ADK / Deterministic RCA Agent"] -->|"Read-Only Tools Only"| Diagnostics["AUREN & RECON Read-Only State"]
    Agent -->|"Proposes"| Plan["Recovery Plan (PENDING_APPROVAL)"]
    Plan -->|"Operator Reviews Evidence"| Decision{"Human Decision"}
    Decision -->|"Reject"| Closed["Plan Rejected (No Mutation)"]
    Decision -->|"Approve (JWT + Role Check)"| Boundary["Bounded Execution Boundary"]
    Boundary -->|"HMAC-SHA256 + Service Token + Idempotency Key"| AUREN["Allowlisted AUREN Recovery Endpoint"]
```

## Security Controls

1. **Operator Auth (`backend/app/api/auth.py`)**: All incident, recovery, and dashboard endpoints validate JWT operator credentials signed with `AUTH_SECRET_KEY`.
2. **No Unrestricted Agent Writes**: Investigation agents have zero direct write tools for AUREN orders, payments, or shipments.
3. **HMAC-SHA256 Service Signing**: Outbound calls from RECON to AUREN include `AUREN_SERVICE_TOKEN` and a timestamped HMAC-SHA256 signature (`AUREN_HMAC_SECRET`).
4. **Audit Trail**: Every proposal, approval, rejection, execution attempt, and verification outcome is persisted with actor identity and timestamp.
