# Contributing to RECON

Thank you for contributing to the **RECON Autonomous Recovery Platform**.

## Development Principles

1. **Preserve Safety Boundaries**: Never bypass human approval gates for state-mutating recovery actions, and never remove idempotency or HMAC verification checks.
2. **Test Against Authoritative State**: Use real SQLite/PostgreSQL assertions and avoid relaxing test assertions or masking errors.
3. **Keep Secrets Out of Git**: Never commit `.env`, `.env.local`, `.env.podman.local`, database files (`*.db`, `*.sqlite*`), SQL dumps, or API keys.

## Local Workflow

1. Create a virtual environment under `backend/.venv` and install `backend/requirements.txt`.
2. Run backend tests from `backend/`:
   ```bash
   pytest
   ```
3. Run frontend type-checking and build from the repository root:
   ```bash
   npm run build
   ```
4. Ensure any new API or event contract changes are documented in `docs/`.
