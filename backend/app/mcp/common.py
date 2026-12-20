"""Shared helpers for RECON read-only MCP servers (validation, correlation, DB lifecycle)."""

from contextlib import contextmanager
import logging
import re
from typing import Iterator

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal

logger = logging.getLogger("recon.mcp.server")

_SENSITIVE_URL_RE = re.compile(r"(postgresql(?:\+\w+)?|sqlite(?:\+\w+)?):\/\/[^\s'\"]+", re.IGNORECASE)
_SQL_FRAGMENT_RE = re.compile(r"\[SQL:.*|\[parameters:.*", re.IGNORECASE | re.DOTALL)


def clean_id(value: str, *, field_name: str, max_len: int = 128) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required.")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} exceeds max length {max_len}.")
    return cleaned


def clamp_limit(limit: int, *, default: int = 10, max_limit: int = 20) -> int:
    try:
        val = int(limit)
    except Exception:
        return default
    return max(1, min(val, max_limit))


@contextmanager
def readonly_db_session() -> Iterator[Session]:
    """Open a short-lived read-only DB session and always roll back / close on exit."""
    db = SessionLocal()
    try:
        yield db
    finally:
        try:
            db.rollback()
        except Exception:
            pass
        db.close()


def _scrub_text(text: str) -> str:
    scrubbed = _SQL_FRAGMENT_RE.sub("", text or "")
    scrubbed = _SENSITIVE_URL_RE.sub("[REDACTED_DB_URL]", scrubbed)
    return scrubbed.strip()


def structured_error(tool_name: str, error: Exception | str, correlation_id: str = "") -> dict:
    """Return a sanitized, structured MCP error without leaking SQL, params, or credentials."""
    if isinstance(error, SQLAlchemyError):
        logger.warning(
            "mcp.tool_error tool=%s correlation_id=%s code=DATABASE_ERROR exc_type=%s detail=%s",
            tool_name,
            correlation_id,
            type(error).__name__,
            _SENSITIVE_URL_RE.sub("[REDACTED_DB_URL]", str(error)),
        )
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "DATABASE_ERROR",
            "category": type(error).__name__,
            "error": "Database query failed; check server logs with correlation_id.",
            "correlation_id": correlation_id,
        }

    if isinstance(error, ValueError):
        safe_msg = _scrub_text(str(error)) or "Invalid input argument."
        logger.warning(
            "mcp.tool_error tool=%s correlation_id=%s code=VALIDATION_ERROR msg=%s",
            tool_name,
            correlation_id,
            safe_msg,
        )
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "VALIDATION_ERROR",
            "category": "ValueError",
            "error": safe_msg,
            "correlation_id": correlation_id,
        }

    if isinstance(error, Exception):
        logger.warning(
            "mcp.tool_error tool=%s correlation_id=%s code=INTERNAL_ERROR exc_type=%s detail=%s",
            tool_name,
            correlation_id,
            type(error).__name__,
            _SENSITIVE_URL_RE.sub("[REDACTED_DB_URL]", str(error)),
        )
        return {
            "ok": False,
            "tool": tool_name,
            "error_code": "INTERNAL_ERROR",
            "category": type(error).__name__,
            "error": "Tool execution failed; check server logs with correlation_id.",
            "correlation_id": correlation_id,
        }

    safe_msg = _scrub_text(str(error)) or "Tool rejected request."
    return {
        "ok": False,
        "tool": tool_name,
        "error_code": "NOT_FOUND_OR_POLICY",
        "category": "ToolPolicyError",
        "error": safe_msg,
        "correlation_id": correlation_id,
    }
