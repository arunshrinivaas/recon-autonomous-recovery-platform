# Deployment Guide

RECON can be run either as a lightweight local Python/Vite stack or as a containerized Podman/Docker Compose stack alongside PostgreSQL, Redpanda/Kafka, and AUREN.

## 1. Local Standalone Setup

### Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```

### Frontend
```bash
npm install
npm run dev
```

## 2. Containerized Stack (Podman / Docker Compose)

Relevant files:
- `compose.yaml`
- `Dockerfile.backend`
- `Dockerfile.frontend`
- `nginx.conf`
- `.env.podman.example`

```bash
cp .env.podman.example .env.podman.local
podman compose up --build
```

## Key Environment Variables

See `.env.example` and `.env.podman.example` for full definitions:
- `DATABASE_URL` (SQLite or PostgreSQL async URL)
- `AUTH_SECRET_KEY`
- `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_TOPIC_COMMERCE_EVENTS`
- `AUREN_API_BASE_URL`, `AUREN_SERVICE_TOKEN`, `AUREN_HMAC_SECRET`
- `RECON_LLM_ROUTING_ENABLED` (`false` for deterministic fallback)
