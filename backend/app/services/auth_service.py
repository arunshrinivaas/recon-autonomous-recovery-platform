import base64
import fcntl
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import tempfile
import threading
import time
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.auth import Operator, OperatorSession

logger = logging.getLogger("recon.auth")

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "VIEWER": frozenset(
        {
            "transactions:read",
            "incidents:read",
            "analytics:read",
            "notifications:read",
            "recovery:read",
            "system:read",
            "dlq:read",
        }
    ),
    "FINANCIAL_OPERATIONS": frozenset(
        {
            "transactions:read",
            "transactions:write",
            "incidents:read",
            "incidents:investigate",
            "analytics:read",
            "notifications:read",
            "recovery:read",
            "recovery:execute",
            "system:read",
            "dlq:read",
        }
    ),
    "RECOVERY_APPROVER": frozenset(
        {
            "transactions:read",
            "incidents:read",
            "analytics:read",
            "notifications:read",
            "recovery:read",
            "recovery:approve",
            "recovery:reject",
            "system:read",
            "dlq:read",
        }
    ),
    "ADMINISTRATOR": frozenset(
        {
            "transactions:read",
            "transactions:write",
            "incidents:read",
            "incidents:investigate",
            "analytics:read",
            "notifications:read",
            "recovery:read",
            "recovery:approve",
            "recovery:execute",
            "recovery:reject",
            "system:read",
            "system:admin",
            "synthetic:manage",
            "dlq:read",
            "dlq:replay",
        }
    ),
}


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def hash_password(password: str) -> str:
    """Memory-hard scrypt password hash (N=16384, r=8, p=1)."""
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dig_b64 = base64.b64encode(digest).decode("ascii")
    return f"scrypt${n}${r}${p}${salt_b64}${dig_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    secret = (settings.session_secret or "").encode("utf-8")
    if secret:
        return hmac.new(secret, raw_token.encode("utf-8"), hashlib.sha256).hexdigest()
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def get_operator_permissions(operator: Operator) -> list[str]:
    base = set(ROLE_PERMISSIONS.get(operator.role.upper(), frozenset()))
    try:
        extra = json.loads(operator.permissions_json or "[]")
        if isinstance(extra, list):
            base.update(str(p) for p in extra)
    except Exception:
        pass
    return sorted(base)


def _aware(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=utc_now().tzinfo)
    return dt


class AuthError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class AuthService:
    MAX_FAILED_ATTEMPTS = 5
    LOCKOUT_MINUTES = 15

    def __init__(self, db: Session):
        self.db = db

    def create_operator(
        self,
        *,
        email: str,
        name: str,
        password: str,
        role: str = "VIEWER",
        extra_permissions: list[str] | None = None,
        status: str = "ACTIVE",
    ) -> Operator:
        norm_email = normalize_email(email)
        if not norm_email or "@" not in norm_email:
            raise AuthError(400, "Valid operator email is required.")
        if not password or len(password) < 8:
            raise AuthError(400, "Password must be at least 8 characters.")
        role_up = role.strip().upper()
        if role_up not in ROLE_PERMISSIONS:
            raise AuthError(400, f"Unsupported role '{role}'.")

        existing = self.db.scalar(select(Operator).where(Operator.email == norm_email))
        if existing:
            raise AuthError(409, f"Operator '{norm_email}' already exists.")

        now = utc_now()
        op = Operator(
            id=f"op_{uuid.uuid4().hex[:12]}",
            email=norm_email,
            name=name.strip() or norm_email.split("@")[0].title(),
            password_hash=hash_password(password),
            role=role_up,
            permissions_json=json.dumps(extra_permissions or []),
            status=status.upper(),
            failed_login_attempts=0,
            created_at=now,
            updated_at=now,
        )
        self.db.add(op)
        self.db.commit()
        self.db.refresh(op)
        return op

    def authenticate(
        self,
        *,
        email: str,
        password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[Operator, OperatorSession, str, str]:
        norm_email = normalize_email(email)
        op = self.db.scalar(select(Operator).where(Operator.email == norm_email))
        if not op:
            raise AuthError(401, "Invalid email or password.")

        now = utc_now()
        if op.status == "DISABLED":
            raise AuthError(403, "Operator account is disabled.")
        if op.status == "LOCKED":
            locked_until = _aware(op.locked_until)
            if locked_until and now < locked_until:
                raise AuthError(403, "Operator account is temporarily locked due to failed logins.")
            if locked_until is None:
                raise AuthError(403, "Operator account is locked.")
            # Lockout window expired -> unlock
            op.status = "ACTIVE"
            op.failed_login_attempts = 0
            op.locked_until = None

        if not verify_password(password, op.password_hash):
            op.failed_login_attempts += 1
            if op.failed_login_attempts >= self.MAX_FAILED_ATTEMPTS:
                op.status = "LOCKED"
                op.locked_until = now + timedelta(minutes=self.LOCKOUT_MINUTES)
            op.updated_at = now
            self.db.commit()
            raise AuthError(401, "Invalid email or password.")

        op.failed_login_attempts = 0
        op.locked_until = None
        op.last_login_at = now
        op.updated_at = now

        raw_token = secrets.token_urlsafe(32)
        raw_csrf = secrets.token_urlsafe(24)
        session = OperatorSession(
            id=f"ses_{uuid.uuid4().hex[:12]}",
            operator_id=op.id,
            token_hash=hash_token(raw_token),
            csrf_token_hash=hash_token(raw_csrf),
            expires_at=now + timedelta(minutes=settings.session_ttl_minutes),
            idle_expires_at=now + timedelta(minutes=settings.session_idle_minutes),
            user_agent=(user_agent or "")[:255] or None,
            ip_address=(ip_address or "")[:64] or None,
            created_at=now,
            last_seen_at=now,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(op)
        self.db.refresh(session)
        return op, session, raw_token, raw_csrf

    def validate_session(self, raw_token: str) -> tuple[Operator, OperatorSession]:
        if not raw_token:
            raise AuthError(401, "Authenticated operator session required.")
        tok_hash = hash_token(raw_token)
        session = self.db.scalar(
            select(OperatorSession).where(OperatorSession.token_hash == tok_hash)
        )
        if not session:
            raise AuthError(401, "Invalid or expired operator session.")
        if session.revoked_at is not None:
            raise AuthError(401, "Operator session has been revoked.")

        now = utc_now()
        exp = _aware(session.expires_at)
        idle_exp = _aware(session.idle_expires_at)
        if (exp and now >= exp) or (idle_exp and now >= idle_exp):
            session.revoked_at = now
            session.revocation_reason = "EXPIRED"
            self.db.commit()
            raise AuthError(401, "Operator session has expired.")

        op = self.db.get(Operator, session.operator_id)
        if not op or op.status != "ACTIVE":
            raise AuthError(403, "Operator account is not active.")

        session.last_seen_at = now
        session.idle_expires_at = min(
            exp, now + timedelta(minutes=settings.session_idle_minutes)
        ) if exp else (now + timedelta(minutes=settings.session_idle_minutes))
        self.db.commit()
        return op, session

    def revoke_session(self, raw_token: str, reason: str = "LOGOUT") -> bool:
        if not raw_token:
            return False
        tok_hash = hash_token(raw_token)
        session = self.db.scalar(
            select(OperatorSession).where(OperatorSession.token_hash == tok_hash)
        )
        if not session or session.revoked_at is not None:
            return False
        session.revoked_at = utc_now()
        session.revocation_reason = reason
        self.db.commit()
        return True

    def revoke_all_operator_sessions(self, operator_id: str, reason: str = "SECURITY_REVOCATION") -> int:
        now = utc_now()
        res = self.db.execute(
            update(OperatorSession)
            .where(
                OperatorSession.operator_id == operator_id,
                OperatorSession.revoked_at.is_(None),
            )
            .values(revoked_at=now, revocation_reason=reason)
        )
        self.db.commit()
        return int(res.rowcount or 0)

    def change_password(self, operator: Operator, current_password: str, new_password: str) -> None:
        if not verify_password(current_password, operator.password_hash):
            raise AuthError(401, "Current password is incorrect.")
        if not new_password or len(new_password) < 8:
            raise AuthError(400, "New password must be at least 8 characters.")
        now = utc_now()
        operator.password_hash = hash_password(new_password)
        operator.password_changed_at = now
        operator.updated_at = now
        self.revoke_all_operator_sessions(operator.id, reason="PASSWORD_CHANGED")
        self.db.commit()

    def admin_reset_password(self, target: Operator, new_password: str, admin_email: str) -> None:
        if not new_password or len(new_password) < 8:
            raise AuthError(400, "New password must be at least 8 characters.")
        now = utc_now()
        target.password_hash = hash_password(new_password)
        target.password_changed_at = now
        target.failed_login_attempts = 0
        target.locked_until = None
        if target.status == "LOCKED":
            target.status = "ACTIVE"
        target.updated_at = now
        self.revoke_all_operator_sessions(target.id, reason="ADMIN_PASSWORD_RESET")
        logger.info(
            "AUDIT_AUTH_EVENT action=OPERATOR_PASSWORD_RESET actor=%s target_id=%s target_email=%s",
            admin_email,
            target.id,
            target.email,
        )
        self.db.commit()


def seed_demo_operators(db: Session) -> None:
    """Seed non-production DEMO/TEST operators. Strictly forbidden in PRODUCTION."""
    if settings.environment == "PRODUCTION":
        return
    if settings.environment not in ("DEMO", "TEST") or not settings.seed_demo_on_startup:
        return

    svc = AuthService(db)
    demo_accounts = [
        ("ops.lead@recon.in", "Ops Lead (Demo)", "demo-password", "ADMINISTRATOR"),
        ("controller@recon.in", "Financial Controller (Demo)", "demo-password", "RECOVERY_APPROVER"),
        ("finops@recon.in", "FinOps Operator (Demo)", "demo-password", "FINANCIAL_OPERATIONS"),
        ("viewer@recon.in", "Audit Viewer (Demo)", "demo-password", "VIEWER"),
    ]
    for email, name, pw, role in demo_accounts:
        if not db.scalar(select(Operator).where(Operator.email == email)):
            svc.create_operator(email=email, name=name, password=pw, role=role)


def bootstrap_configured_admin(db: Session) -> Operator | None:
    """Create initial admin from explicit env vars (RECON_BOOTSTRAP_ADMIN_EMAIL/PASSWORD)."""
    email = settings.bootstrap_admin_email
    pw = settings.bootstrap_admin_password
    if not email or not pw:
        return None
    norm = normalize_email(email)
    existing = db.scalar(select(Operator).where(Operator.email == norm))
    if existing:
        return existing
    return AuthService(db).create_operator(
        email=norm,
        name="RECON Administrator",
        password=pw,
        role="ADMINISTRATOR",
    )


class SlidingWindowRateLimiter:
    """Thread-safe and multi-process-safe sliding window rate limiter backed by local SQLite + flock."""

    def __init__(self, state_key: str | None = None):
        self._lock = threading.Lock()
        digest = hashlib.sha256((state_key or settings.database_url).encode("utf-8")).hexdigest()[:12]
        self._db_path = os.path.join(tempfile.gettempdir(), f"recon_ratelimit_{digest}.db")
        self._lock_path = f"{self._db_path}.lock"
        self._initialized = False

    def _ensure_table(self, conn: sqlite3.Connection) -> None:
        if not self._initialized:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rate_limit_events ("
                "bucket_key TEXT NOT NULL, ts REAL NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_rl_key_ts ON rate_limit_events (bucket_key, ts)"
            )
            self._initialized = True

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            with open(self._lock_path, "a+") as lfh:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
                try:
                    conn = sqlite3.connect(self._db_path, timeout=5.0)
                    try:
                        self._ensure_table(conn)
                        conn.execute(
                            "DELETE FROM rate_limit_events WHERE bucket_key = ? AND ts <= ?",
                            (key, cutoff),
                        )
                        rows = conn.execute(
                            "SELECT ts FROM rate_limit_events WHERE bucket_key = ? ORDER BY ts ASC",
                            (key,),
                        ).fetchall()
                        if len(rows) >= limit:
                            oldest = float(rows[0][0])
                            retry_after = max(1, int(oldest + window_seconds - now))
                            conn.commit()
                            return False, retry_after
                        conn.execute(
                            "INSERT INTO rate_limit_events (bucket_key, ts) VALUES (?, ?)",
                            (key, now),
                        )
                        conn.commit()
                        return True, 0
                    finally:
                        conn.close()
                finally:
                    fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    def reset(self) -> None:
        with self._lock:
            with open(self._lock_path, "a+") as lfh:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
                try:
                    conn = sqlite3.connect(self._db_path, timeout=5.0)
                    try:
                        self._ensure_table(conn)
                        conn.execute("DELETE FROM rate_limit_events")
                        conn.commit()
                    finally:
                        conn.close()
                finally:
                    fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


rate_limiter = SlidingWindowRateLimiter()
