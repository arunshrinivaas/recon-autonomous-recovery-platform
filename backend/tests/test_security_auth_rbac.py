from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, settings
from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.auth import Operator, OperatorSession
from backend.app.services.auth_service import AuthService, hash_token, rate_limiter


def test_authentication_lifecycle_lockout_expiry_and_password_revocation(
    client: TestClient, db_session: Session
):
    svc = AuthService(db_session)
    op = svc.create_operator(
        email="finops.sec@recon.in",
        name="FinOps Sec",
        password="ValidPassword!234",
        role="FINANCIAL_OPERATIONS",
    )
    # Never store plaintext password
    assert op.password_hash.startswith("scrypt$")
    assert "ValidPassword!234" not in op.password_hash

    # 1. Arbitrary credentials rejected
    r_arb = client.post(
        "/api/auth/login",
        json={"email": "anyone@recon.in", "password": "any-password"},
    )
    assert r_arb.status_code == 401

    # 2. Wrong password triggers lockout after 5 attempts
    for _ in range(5):
        r_bad = client.post(
            "/api/auth/login",
            json={"email": "finops.sec@recon.in", "password": "WrongPassword!"},
        )
    assert r_bad.status_code == 401
    db_session.refresh(op)
    assert op.status == "LOCKED"

    # Even valid password rejected while locked
    r_locked = client.post(
        "/api/auth/login",
        json={"email": "finops.sec@recon.in", "password": "ValidPassword!234"},
    )
    assert r_locked.status_code == 403

    # Unlock & test DISABLED account
    op.status = "DISABLED"
    op.failed_login_attempts = 0
    op.locked_until = None
    db_session.commit()
    r_dis = client.post(
        "/api/auth/login",
        json={"email": "finops.sec@recon.in", "password": "ValidPassword!234"},
    )
    assert r_dis.status_code == 403

    # Re-enable -> login succeeds, HttpOnly cookie set, raw token NOT in JSON
    op.status = "ACTIVE"
    db_session.commit()
    r_ok = client.post(
        "/api/auth/login",
        json={"email": "finops.sec@recon.in", "password": "ValidPassword!234"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert "token" not in body
    assert body["csrf_token"]
    set_cookie_hdr = "; ".join(r_ok.headers.get_list("set-cookie"))
    assert "HttpOnly" in set_cookie_hdr or "httponly" in set_cookie_hdr.lower()
    assert settings.session_cookie_name in client.cookies

    # Raw token is NOT stored in DB
    raw_ses_cookie = client.cookies.get(settings.session_cookie_name)
    ses_row = db_session.scalar(
        select(OperatorSession).where(OperatorSession.operator_id == op.id)
    )
    assert ses_row is not None
    assert ses_row.token_hash != raw_ses_cookie
    assert ses_row.token_hash == hash_token(raw_ses_cookie)

    # /api/auth/me restores session
    assert client.get("/api/auth/me").status_code == 200

    # Password change revokes previous sessions
    csrf = body["csrf_token"]
    r_cpw = client.post(
        "/api/auth/change-password",
        json={
            "current_password": "ValidPassword!234",
            "new_password": "NewStrongPassword!567",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r_cpw.status_code == 200
    db_session.refresh(ses_row)
    assert ses_row.revoked_at is not None
    assert ses_row.revocation_reason == "PASSWORD_CHANGED"

    # Re-login with new password and test logout revocation + expired session rejection
    r_ok2 = client.post(
        "/api/auth/login",
        json={"email": "finops.sec@recon.in", "password": "NewStrongPassword!567"},
    )
    assert r_ok2.status_code == 200
    csrf2 = r_ok2.json()["csrf_token"]

    # Expire session in DB -> rejected with 401
    ses2 = db_session.scalar(
        select(OperatorSession)
        .where(OperatorSession.operator_id == op.id, OperatorSession.revoked_at.is_(None))
    )
    assert ses2 is not None
    ses2.expires_at = utc_now() - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/api/auth/me").status_code == 401

    # Fresh login -> logout revokes session
    rate_limiter.reset()
    r_ok3 = client.post(
        "/api/auth/login",
        json={"email": "finops.sec@recon.in", "password": "NewStrongPassword!567"},
    )
    assert r_ok3.status_code == 200
    csrf3 = r_ok3.json()["csrf_token"]
    r_out = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf3})
    assert r_out.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_rbac_enforcement_and_unauthorized_rejection(client: TestClient, db_session: Session):
    # 1. Unauthenticated operational endpoints must return 401
    for method, path in [
        ("GET", "/api/dashboard/summary"),
        ("GET", "/api/transactions"),
        ("POST", "/api/transactions/scan"),
        ("GET", "/api/incidents"),
        ("GET", "/api/recoveries"),
        ("GET", "/api/system/health"),
        ("GET", "/api/system/analytics"),
        ("GET", "/api/system/notifications"),
        ("GET", "/api/system/dlq"),
        ("POST", "/api/synthetic/reset"),
    ]:
        res = client.request(method, path)
        assert res.status_code == 401, f"{method} {path} returned {res.status_code}"

    # Health check remains public
    assert client.get("/api/health").status_code == 200

    svc = AuthService(db_session)
    svc.create_operator(email="viewer@recon.in", name="Viewer", password="ViewerPass!123", role="VIEWER")
    svc.create_operator(
        email="finops@recon.in", name="FinOps", password="FinOpsPass!123", role="FINANCIAL_OPERATIONS"
    )
    svc.create_operator(
        email="approver@recon.in", name="Approver", password="ApproverPass!123", role="RECOVERY_APPROVER"
    )
    admin = svc.create_operator(
        email="admin@recon.in", name="Admin", password="AdminPass!123", role="ADMINISTRATOR"
    )

    # VIEWER: can read, cannot write/investigate/approve/execute/replay/synthetic
    r_v = client.post("/api/auth/login", json={"email": "viewer@recon.in", "password": "ViewerPass!123"})
    v_csrf = {"X-CSRF-Token": r_v.json()["csrf_token"]}
    assert client.get("/api/transactions").status_code == 200
    assert client.post("/api/transactions/scan", headers=v_csrf).status_code == 403
    assert client.post("/api/recoveries/rec_missing/approve", headers=v_csrf).status_code == 403
    assert client.post("/api/recoveries/rec_missing/execute", headers=v_csrf).status_code == 403
    assert client.post("/api/synthetic/reset", headers=v_csrf).status_code == 403

    # FINANCIAL_OPERATIONS: cannot approve or administer operators
    r_f = client.post("/api/auth/login", json={"email": "finops@recon.in", "password": "FinOpsPass!123"})
    f_csrf = {"X-CSRF-Token": r_f.json()["csrf_token"]}
    assert client.post("/api/transactions/scan", headers=f_csrf).status_code == 200
    assert client.post("/api/recoveries/rec_missing/approve", headers=f_csrf).status_code == 403
    assert (
        client.post(
            "/api/auth/admin/operators",
            json={"email": "x@recon.in", "name": "X", "password": "Password!123", "role": "VIEWER"},
            headers=f_csrf,
        ).status_code
        == 403
    )

    # RECOVERY_APPROVER: cannot execute or administer operators
    r_a = client.post(
        "/api/auth/login", json={"email": "approver@recon.in", "password": "ApproverPass!123"}
    )
    a_csrf = {"X-CSRF-Token": r_a.json()["csrf_token"]}
    assert client.post("/api/recoveries/rec_missing/execute", headers=a_csrf).status_code == 403
    assert client.post("/api/recoveries/rec_missing/approve", headers=a_csrf).status_code == 404

    # ADMINISTRATOR: can create operator & reset password with audit log
    r_adm = client.post("/api/auth/login", json={"email": "admin@recon.in", "password": "AdminPass!123"})
    adm_csrf = {"X-CSRF-Token": r_adm.json()["csrf_token"]}
    created = client.post(
        "/api/auth/admin/operators",
        json={"email": "new.op@recon.in", "name": "New Op", "password": "Password!123", "role": "VIEWER"},
        headers=adm_csrf,
    )
    assert created.status_code == 201
    new_op_id = created.json()["id"]
    reset_res = client.post(
        f"/api/auth/admin/operators/{new_op_id}/reset-password",
        json={"new_password": "ResetPassword!456"},
        headers=adm_csrf,
    )
    assert reset_res.status_code == 200
    # Verify new password works
    r_new = client.post(
        "/api/auth/login",
        json={"email": "new.op@recon.in", "password": "ResetPassword!456"},
    )
    assert r_new.status_code == 200


def test_csrf_origin_validation_and_security_headers(client: TestClient, db_session: Session):
    AuthService(db_session).create_operator(
        email="csrf@recon.in", name="CSRF", password="CsrfPassword!123", role="ADMINISTRATOR"
    )
    r = client.post("/api/auth/login", json={"email": "csrf@recon.in", "password": "CsrfPassword!123"})
    assert r.status_code == 200
    csrf = r.json()["csrf_token"]

    # Security headers present
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("cache-control") == "no-store"

    # Missing X-CSRF-Token on cookie-authenticated POST -> 403
    assert client.post("/api/transactions/scan").status_code == 403

    # Disallowed Origin header -> 403
    assert (
        client.post(
            "/api/transactions/scan",
            headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example.com"},
        ).status_code
        == 403
    )

    # Valid CSRF + allowed Origin -> 200
    assert (
        client.post(
            "/api/transactions/scan",
            headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:5174"},
        ).status_code
        == 200
    )


def test_login_rate_limiting(client: TestClient, db_session: Session):
    rate_limiter.reset()
    for i in range(settings.rate_limit_login_max):
        res = client.post("/api/auth/login", json={"email": f"nobody{i}@recon.in", "password": "bad"})
        assert res.status_code == 401
    blocked = client.post("/api/auth/login", json={"email": "nobody@recon.in", "password": "bad"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers or "retry-after" in blocked.headers


def test_production_fail_closed_configuration():
    valid_prod = dict(
        environment="PRODUCTION",
        database_mode="postgresql",
        database_url="postgresql+psycopg://recon:secret@pg.internal:5432/recon",
        event_bus_mode="kafka",
        kafka_bootstrap_servers="kafka-1.internal:9092",
        seed_demo_on_startup=False,
        debug=False,
        cors_origins="https://recon.example.com",
        session_secret="a" * 32,
        cookie_secure=True,
        auren_api_url="https://auren.internal",
        auren_service_token="svc_auren_prod_token_987654321",
    )
    s = Settings(**valid_prod)
    assert s.environment == "PRODUCTION"
    assert s.is_cookie_secure() is True

    # Reject insecure/missing AUREN URL and weak/missing AUREN service token in PRODUCTION
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "auren_api_url": "http://auren.internal"})
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "auren_api_url": ""})
    secret_candidate = "short_secret_tok"
    with pytest.raises(ValidationError) as exc_info:
        Settings(**{**valid_prod, "auren_service_token": "dev-token"})
    assert "dev-token" not in exc_info.value.errors()[0]["msg"]
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "auren_service_token": secret_candidate[:8]})

    # Reject SQLite in PRODUCTION
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "database_mode": "sqlite", "database_url": "sqlite:///./backend/recon.db"})

    # Reject simulated Kafka in PRODUCTION
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "event_bus_mode": "simulated"})

    # Reject wildcard CORS
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "cors_origins": "*"})

    # Reject missing session secret
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "session_secret": "short"})

    # Reject demo seeding in PRODUCTION
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "seed_demo_on_startup": True})

    # Reject insecure cookie in PRODUCTION
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "cookie_secure": False})

    # Reject unsafe default bootstrap password
    with pytest.raises(ValidationError):
        Settings(**{**valid_prod, "bootstrap_admin_password": "demo-password"})

    # DEVELOPMENT and TEST remain functional
    dev = Settings(environment="DEVELOPMENT")
    assert dev.database_mode == "sqlite"
    tst = Settings(environment="TEST")
    assert tst.environment == "TEST"


def test_trusted_proxy_ip_extraction_and_spoofing_protection(monkeypatch):
    from starlette.requests import Request
    from backend.app.api.auth import _client_ip

    def _make_req(peer: str, xff: str | None = None) -> Request:
        headers = []
        if xff is not None:
            headers.append((b"x-forwarded-for", xff.encode("ascii")))
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": headers,
            "client": (peer, 12345),
        }
        return Request(scope)

    # 1. No trusted proxies configured -> ignores XFF
    monkeypatch.setattr(settings, "trusted_proxies", "")
    assert _client_ip(_make_req("10.0.0.5", "203.0.113.10")) == "10.0.0.5"

    # 2. Untrusted peer -> ignores XFF even when trusted_proxies is set
    monkeypatch.setattr(settings, "trusted_proxies", "10.0.0.0/8,172.16.0.0/12")
    assert _client_ip(_make_req("198.51.100.4", "1.2.3.4")) == "198.51.100.4"

    # 3. Trusted proxy with spoofed leftmost IP -> right-to-left stops at real client (203.0.113.9)
    assert _client_ip(_make_req("10.0.0.5", "1.2.3.4, 203.0.113.9")) == "203.0.113.9"

    # 4. Multi-hop trusted proxy chain -> skips both trusted proxies, returns real client
    assert _client_ip(_make_req("10.0.0.5", "203.0.113.9, 172.16.0.10")) == "203.0.113.9"


def test_multiprocess_rate_limiter_enforces_shared_quota(tmp_path):
    import json
    import os
    import subprocess
    import sys

    state_key = f"sqlite:///{tmp_path / 'rl_shared.db'}"
    script = (
        "import json, sys\n"
        "from backend.app.services.auth_service import SlidingWindowRateLimiter\n"
        "rl = SlidingWindowRateLimiter(state_key=sys.argv[1])\n"
        "results = [rl.check('login:203.0.113.5', 3, 60)[0] for _ in range(int(sys.argv[2]))]\n"
        "print(json.dumps(results))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.getcwd()

    p1 = subprocess.run(
        [sys.executable, "-c", script, state_key, "2"],
        capture_output=True, text=True, env=env, timeout=10,
    )
    assert p1.returncode == 0, p1.stderr
    assert json.loads(p1.stdout.strip()) == [True, True]

    # Second independent process shares the same 3-request window -> only 1 more allowed
    p2 = subprocess.run(
        [sys.executable, "-c", script, state_key, "2"],
        capture_output=True, text=True, env=env, timeout=10,
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout.strip()) == [True, False]
