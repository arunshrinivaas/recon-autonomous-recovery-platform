# Security Policy

## Security Architecture Highlights

- **Operator Authentication & RBAC**: All incident investigation, approval, and execution endpoints require authenticated operator/admin sessions (`AUTH_SECRET_KEY`).
- **Bounded Recovery Execution**: RECON can only invoke explicitly allowlisted, schema-validated recovery actions (`POST /api/v1/internal/recovery/shipments/{order_number}/retry`, etc.) with idempotency keys.
- **Authenticated Cross-Service Calls**: Communication with AUREN's internal recovery API uses `AUREN_SERVICE_TOKEN` and HMAC-SHA256 request signing (`AUREN_HMAC_SECRET`).
- **Secret Exclusion**: Local `.env*`, database snapshots, and private keys are excluded via `.gitignore`.

## Reporting a Vulnerability

Please do not open public GitHub issues for security vulnerabilities or leaked credentials. Contact the repository maintainer privately with reproduction steps and affected components.
