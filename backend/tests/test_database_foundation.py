from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from pydantic import ValidationError

from backend.app import database
from backend.app.config import Settings
from backend.app.database import Base, get_engine
import backend.app.models  # noqa: F401


def test_default_settings_use_sqlite():
    s = Settings()
    assert s.database_mode == "sqlite"
    assert s.database_url == "sqlite:///./backend/recon.db"


def test_reject_unsupported_database_mode():
    with pytest.raises(ValidationError):
        Settings(database_mode="mysql")


def test_reject_postgresql_without_valid_url_never_falls_back():
    with pytest.raises(ValidationError):
        Settings(database_mode="postgresql", database_url="sqlite:///./backend/recon.db")

    with pytest.raises(ValidationError):
        Settings(database_mode="postgresql", database_url="")


def test_postgresql_settings_mask_credentials_and_configure_pool():
    s = Settings(
        database_mode="postgresql",
        database_url="postgresql+psycopg://recon_user:super_secret@pg.example.internal:5432/recon",
    )
    masked = s.safe_database_url()
    assert "super_secret" not in masked
    assert "***" in masked

    eng = get_engine(s.database_url, s.database_mode)
    assert eng.dialect.name == "postgresql"
    assert eng.pool._pre_ping is True
    eng.dispose()


def test_alembic_recognizes_all_models():
    cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(cfg)
    assert script is not None
    assert len(Base.metadata.tables) == 28


def test_test_isolation_does_not_target_recon_db(db_session):
    assert "recon.db" not in str(database.engine.url)
