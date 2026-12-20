from collections.abc import Generator
import os
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app import database
from backend.app.config import settings
from backend.app.database import Base, get_db
from backend.app.main import app
from backend.app.services.auth_service import AuthService, rate_limiter


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    original_engine = database.engine
    test_url = os.getenv("RECON_TEST_DATABASE_URL")

    if test_url and test_url.startswith("postgresql"):
        test_engine = create_engine(test_url, pool_pre_ping=True, future=True)
        with test_engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    else:
        test_engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )

    database.configure_database(test_engine)
    rate_limiter.reset()
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    if test_url and test_url.startswith("postgresql"):
        with test_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_rag_chunks_embedding_hnsw "
                    "ON rag_chunks USING hnsw (embedding vector_cosine_ops)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_rag_chunks_search_tsv_gin "
                    "ON rag_chunks USING gin (search_tsv)"
                )
            )
            conn.execute(
                text(
                    "CREATE OR REPLACE FUNCTION rag_chunks_tsv_trigger() RETURNS trigger AS $$ "
                    "BEGIN "
                    "NEW.search_tsv := to_tsvector('english', coalesce(NEW.section_heading, '') || ' ' || coalesce(NEW.content, '')); "
                    "RETURN NEW; "
                    "END $$ LANGUAGE plpgsql;"
                )
            )
            conn.execute(text("DROP TRIGGER IF EXISTS trg_rag_chunks_tsv ON rag_chunks"))
            conn.execute(
                text(
                    "CREATE TRIGGER trg_rag_chunks_tsv "
                    "BEFORE INSERT OR UPDATE OF section_heading, content ON rag_chunks "
                    "FOR EACH ROW EXECUTE FUNCTION rag_chunks_tsv_trigger();"
                )
            )
    session = database.SessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()
        database.configure_database(original_engine)


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    orig_seed = settings.seed_demo_on_startup
    settings.seed_demo_on_startup = False
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        settings.seed_demo_on_startup = orig_seed
        app.dependency_overrides.clear()


@pytest.fixture()
def auth_client(client: TestClient, db_session: Session) -> TestClient:
    AuthService(db_session).create_operator(
        email="ops.lead@recon.in",
        name="Ops Lead",
        password="StrongTestPassword!123",
        role="ADMINISTRATOR",
    )
    resp = client.post(
        "/api/auth/login",
        json={"email": "ops.lead@recon.in", "password": "StrongTestPassword!123"},
    )
    assert resp.status_code == 200
    csrf = resp.json()["csrf_token"]
    client.headers.update({"X-CSRF-Token": csrf})
    return client
