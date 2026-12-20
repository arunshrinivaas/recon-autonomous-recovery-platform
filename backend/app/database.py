from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config import settings


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_engine(db_url: str | None = None, database_mode: str | None = None) -> Engine:
    url = db_url or settings.database_url
    mode = (database_mode or settings.database_mode).lower()

    if mode == "sqlite" or url.startswith("sqlite"):
        kwargs: dict = {
            "connect_args": {"check_same_thread": False},
            "future": True,
        }
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
        return create_engine(url, **kwargs)

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
        future=True,
    )


engine: Engine = get_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def configure_database(custom_engine: Engine) -> None:
    """Rebind global engine and SessionLocal (primarily for isolated test fixtures)."""
    global engine, SessionLocal
    engine = custom_engine
    SessionLocal = sessionmaker(
        bind=custom_engine, autoflush=False, autocommit=False, future=True
    )


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
