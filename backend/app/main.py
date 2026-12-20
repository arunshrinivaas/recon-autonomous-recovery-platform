import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select, text

from sqlalchemy.pool import StaticPool
from backend.app import database
from backend.app.api import auth, dashboard, demo, incidents, recovery, synthetic, system, transactions
from backend.app.config import settings
from backend.app.database import Base
from backend.app.models.consumer_idempotency import KafkaDlqEvent
from backend.app.models.incident import Incident
from backend.app.models.outbox import OutboxEvent
from backend.app.models.telemetry import KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.schemas.transaction import HealthResponse
from backend.app.seed.demo_data import seed_demo_data
from backend.app.services.auth_service import bootstrap_configured_admin, seed_demo_operators
from backend.app.services.kafka_publisher import kafka_publisher
from backend.app.services.model_gateway import model_gateway
from backend.app.services.observability import metrics
from backend.app.services.worker_lifecycle import background_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("recon.backend")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Initializing RECON database (mode=%s, url=%s, mcp_mode=%s)...",
        settings.database_mode,
        settings.safe_database_url(),
        settings.mcp_mode,
    )
    if settings.mcp_mode not in ("disabled", "stdio"):
        raise ValueError(f"Unsupported RECON_MCP_MODE '{settings.mcp_mode}'.")
    if settings.environment != "PRODUCTION":
        Base.metadata.create_all(bind=database.engine)
    with database.SessionLocal() as db:
        bootstrap_configured_admin(db)
        if settings.seed_demo_on_startup and settings.environment in ("DEMO", "TEST"):
            seed_demo_operators(db)
        if settings.seed_demo_on_startup and settings.environment == "DEMO":
            existing_count = db.scalar(select(func.count()).select_from(Transaction)) or 0
            if existing_count == 0:
                seed_demo_data(db)
                logger.info("Seeded baseline DEMO transactions and ran outbox investigation.")
            else:
                logger.info("Preserving %d existing transactions on startup.", existing_count)
    await background_manager.start()
    try:
        yield
    finally:
        await background_manager.stop()
        if not isinstance(database.engine.pool, StaticPool):
            database.engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version="3.0.0",
    debug=settings.debug,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.parse_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if settings.environment == "PRODUCTION":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.get("/api/health", response_model=HealthResponse, tags=["health"])
def health_check() -> HealthResponse:
    with database.SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return HealthResponse(
        status="ok",
        environment=settings.environment,
        database="connected",
    )


@app.get("/api/ready", tags=["health"])
def readiness_check() -> JSONResponse:
    """Readiness probe: checks DB and Kafka broker connectivity; AI outage degrades rather than failing readiness."""
    import socket

    db_ok = True
    try:
        with database.SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    is_kafka_mode = settings.event_bus_mode == "kafka"
    if not is_kafka_mode:
        kafka_ok = True
    elif settings.runtime_role == "api":
        # API role does not run in-process KafkaOutboxPublisher; probe broker TCP reachability directly.
        first_broker = (settings.kafka_bootstrap_servers or "127.0.0.1:9092").split(",")[0].strip()
        host, _, port_str = first_broker.rpartition(":")
        try:
            with socket.create_connection((host or "127.0.0.1", int(port_str or 9092)), timeout=1.0):
                kafka_ok = True
        except OSError:
            kafka_ok = False
    else:
        kafka_ok = kafka_publisher.kafka_connected

    ai_health = model_gateway.get_provider_health()
    ready = db_ok and kafka_ok
    payload = {
        "ready": ready,
        "environment": settings.environment,
        "runtime_role": settings.runtime_role,
        "database": "connected" if db_ok else "unavailable",
        "kafka": ("connected" if kafka_ok else "unavailable") if is_kafka_mode else "simulated",
        "ai_provider": ai_health["active_provider"],
        "ai_available": ai_health["provider_available"],
        "ai_degraded": not ai_health["provider_available"],
    }
    return JSONResponse(status_code=200 if ready else 503, content=payload)


@app.get("/metrics", response_class=PlainTextResponse, tags=["observability"])
def prometheus_metrics() -> Response:
    """Minimal Prometheus-compatible operational metrics (low-cardinality, no PII/secrets)."""
    with database.SessionLocal() as db:
        dlq_depth = db.scalar(select(func.count()).select_from(KafkaDlqEvent)) or 0
        outbox_pending = db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "PENDING")) or 0
        kafka_lag_total = db.scalar(select(func.coalesce(func.sum(KafkaEvent.lag_count), 0))) or 0
        incidents_open = db.scalar(select(func.count()).select_from(Incident).where(Incident.status.in_(["OPEN", "INVESTIGATING", "AWAITING_APPROVAL"]))) or 0
        incidents_resolved = db.scalar(select(func.count()).select_from(Incident).where(Incident.status == "RESOLVED")) or 0
    extra = {
        "recon_dlq_depth": float(dlq_depth),
        "recon_outbox_pending": float(outbox_pending),
        "recon_kafka_consumer_lag": float(kafka_lag_total),
        "recon_incidents_open": float(incidents_open),
        "recon_incidents_resolved_total": float(incidents_resolved),
    }
    body = metrics.render_prometheus(extra_gauges=extra)
    return PlainTextResponse(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")


app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(transactions.router)
app.include_router(incidents.router)
app.include_router(recovery.router)
app.include_router(system.router)
app.include_router(synthetic.router)
app.include_router(demo.router)
