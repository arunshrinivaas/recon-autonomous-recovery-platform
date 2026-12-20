import hmac
import ipaddress
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.auth import Operator
from backend.app.services.auth_service import (
    AuthError,
    AuthService,
    get_operator_permissions,
    hash_token,
    rate_limiter,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateOperatorRequest(BaseModel):
    email: str
    name: str
    password: str
    role: str = "VIEWER"


class AdminResetPasswordRequest(BaseModel):
    new_password: str


class UpdateOperatorStatusRequest(BaseModel):
    status: str  # ACTIVE | DISABLED | LOCKED


def _parse_trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in (settings.trusted_proxies or "").split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted_proxy(ip_str: str, nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    if not nets:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in nets)


def _client_ip(request: Request) -> str:
    peer_ip = request.client.host if (request.client and request.client.host) else "unknown"
    trusted_nets = _parse_trusted_proxy_networks()
    if not trusted_nets or not _is_trusted_proxy(peer_ip, trusted_nets):
        return peer_ip

    xff = request.headers.get("x-forwarded-for")
    if not xff:
        return peer_ip

    hops = [part.strip() for part in xff.split(",") if part.strip()]
    valid_hops: list[str] = []
    for hop in hops:
        try:
            ipaddress.ip_address(hop)
            valid_hops.append(hop)
        except ValueError:
            # Stop trusting malformed forwarded chain; fall back to immediate peer
            return peer_ip

    if not valid_hops:
        return peer_ip

    # Walk right-to-left: first non-trusted-proxy IP is the true client IP
    for hop in reversed(valid_hops):
        if not _is_trusted_proxy(hop, trusted_nets):
            return hop
    return valid_hops[0]


def _set_auth_cookies(response: Response, raw_session: str, raw_csrf: str) -> None:
    secure = settings.is_cookie_secure()
    max_age = settings.session_ttl_minutes * 60
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_session,
        httponly=True,
        secure=secure,
        samesite=settings.cookie_samesite,
        domain=settings.cookie_domain,
        path="/",
        max_age=max_age,
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=raw_csrf,
        httponly=False,
        secure=secure,
        samesite=settings.cookie_samesite,
        domain=settings.cookie_domain,
        path="/",
        max_age=max_age,
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(key=settings.session_cookie_name, path="/", domain=settings.cookie_domain)
    response.delete_cookie(key=settings.csrf_cookie_name, path="/", domain=settings.cookie_domain)


def _operator_payload(op: Operator) -> dict:
    return {
        "id": op.id,
        "name": op.name,
        "email": op.email,
        "role": op.role,
        "permissions": get_operator_permissions(op),
    }


def _verify_origin_and_csrf(request: Request, session_csrf_hash: str) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    origin = request.headers.get("origin")
    if origin:
        norm_origin = origin.strip().rstrip("/")
        allowed = set(settings.parse_cors_origins())
        base_parts = urlsplit(str(request.base_url))
        self_origin = f"{base_parts.scheme}://{base_parts.netloc}"
        if norm_origin != self_origin and norm_origin not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin not allowed for state-changing request.",
            )

    csrf_header = request.headers.get("x-csrf-token")
    if not csrf_header:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing X-CSRF-Token header.",
        )
    if not hmac.compare_digest(hash_token(csrf_header), session_csrf_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid CSRF token.",
        )


def require_operator(request: Request, db: Session = Depends(get_db)) -> dict:
    cookie_token = request.cookies.get(settings.session_cookie_name)
    auth_header = request.headers.get("authorization")
    bearer_token = None
    if auth_header and auth_header.startswith("Bearer "):
        bearer_token = auth_header.removeprefix("Bearer ").strip()

    raw_token = cookie_token or bearer_token
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated operator session required.",
        )

    try:
        op, session = AuthService(db).validate_session(raw_token)
    except AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err

    # Enforce Origin + CSRF validation on cookie-authenticated state-changing requests
    if cookie_token:
        _verify_origin_and_csrf(request, session.csrf_token_hash)

    return {
        "id": op.id,
        "name": op.name,
        "email": op.email,
        "role": op.role,
        "permissions": get_operator_permissions(op),
        "session_id": session.id,
    }


def require_permission(permission: str):
    def _dep(operator: dict = Depends(require_operator)) -> dict:
        if permission not in operator.get("permissions", []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission '{permission}'.",
            )
        return operator

    return _dep


def rate_limit(bucket: str, limit: int | None = None):
    def _dep(request: Request) -> None:
        max_reqs = limit if limit is not None else settings.rate_limit_sensitive_max
        key = f"{bucket}:{_client_ip(request)}"
        allowed, retry_after = rate_limiter.check(key, max_reqs, settings.rate_limit_window_seconds)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

    return _dep


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    ip = _client_ip(request)
    allowed, retry_after = rate_limiter.check(
        f"login:{ip}", settings.rate_limit_login_max, settings.rate_limit_window_seconds
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        op, _, raw_session, raw_csrf = AuthService(db).authenticate(
            email=payload.email,
            password=payload.password,
            ip_address=ip,
            user_agent=request.headers.get("user-agent"),
        )
    except AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err

    _set_auth_cookies(response, raw_session, raw_csrf)
    return {
        "user": _operator_payload(op),
        "csrf_token": raw_csrf,
    }


@router.get("/me")
def get_current_operator(
    request: Request,
    operator: dict = Depends(require_operator),
) -> dict:
    return {
        "user": {
            "id": operator["id"],
            "name": operator["name"],
            "email": operator["email"],
            "role": operator["role"],
            "permissions": operator["permissions"],
        },
        "csrf_token": request.cookies.get(settings.csrf_cookie_name),
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw_token = auth_header.removeprefix("Bearer ").strip()
    if raw_token:
        AuthService(db).revoke_session(raw_token, reason="LOGOUT")
    _clear_auth_cookies(response)
    return {"status": "logged_out"}


@router.post("/change-password", dependencies=[Depends(rate_limit("change_password", 10))])
def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    operator: dict = Depends(require_operator),
    db: Session = Depends(get_db),
) -> dict:
    op = db.get(Operator, operator["id"])
    if not op:
        raise HTTPException(status_code=404, detail="Operator not found.")
    try:
        AuthService(db).change_password(op, payload.current_password, payload.new_password)
    except AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err
    _clear_auth_cookies(response)
    return {"status": "password_changed"}


@router.post(
    "/admin/operators",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("admin_ops", 20))],
)
def create_operator_admin(
    payload: CreateOperatorRequest,
    admin: dict = Depends(require_permission("system:admin")),
    db: Session = Depends(get_db),
) -> dict:
    try:
        op = AuthService(db).create_operator(
            email=payload.email,
            name=payload.name,
            password=payload.password,
            role=payload.role,
        )
    except AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err
    return _operator_payload(op)


@router.post(
    "/admin/operators/{operator_id}/reset-password",
    dependencies=[Depends(rate_limit("admin_reset_pw", 10))],
)
def admin_reset_password(
    operator_id: str,
    payload: AdminResetPasswordRequest,
    admin: dict = Depends(require_permission("system:admin")),
    db: Session = Depends(get_db),
) -> dict:
    target = db.get(Operator, operator_id)
    if not target:
        raise HTTPException(status_code=404, detail="Operator not found.")
    try:
        AuthService(db).admin_reset_password(target, payload.new_password, admin["email"])
    except AuthError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from err
    return {"status": "password_reset", "operator_id": target.id}


@router.patch(
    "/admin/operators/{operator_id}/status",
    dependencies=[Depends(rate_limit("admin_ops", 20))],
)
def admin_update_operator_status(
    operator_id: str,
    payload: UpdateOperatorStatusRequest,
    admin: dict = Depends(require_permission("system:admin")),
    db: Session = Depends(get_db),
) -> dict:
    target = db.get(Operator, operator_id)
    if not target:
        raise HTTPException(status_code=404, detail="Operator not found.")
    st = payload.status.strip().upper()
    if st not in ("ACTIVE", "DISABLED", "LOCKED"):
        raise HTTPException(status_code=400, detail="Invalid operator status.")
    target.status = st
    if st != "ACTIVE":
        AuthService(db).revoke_all_operator_sessions(target.id, reason=f"ACCOUNT_{st}")
    db.commit()
    return {"operator_id": target.id, "status": target.status}
