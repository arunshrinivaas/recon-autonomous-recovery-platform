import ipaddress
from urllib.parse import urlsplit, urlunsplit
from pydantic import model_validator
from pydantic_settings import BaseSettings

SUPPORTED_ENVIRONMENTS = ("DEVELOPMENT", "DEMO", "TEST", "PRODUCTION")
UNSAFE_PASSWORDS = {"demo-password", "admin", "password", "changeme", "123456", "recon"}


class Settings(BaseSettings):
    app_name: str = "RECON Backend"
    environment: str = "DEMO"  # DEVELOPMENT | DEMO | TEST | PRODUCTION
    debug: bool = False
    runtime_role: str = "all"  # all | api | worker

    database_mode: str = "sqlite"  # sqlite | postgresql
    database_url: str = "sqlite:///./backend/recon.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle: int = 1800
    seed_demo_on_startup: bool = True

    event_bus_mode: str = "simulated"  # simulated | kafka
    kafka_bootstrap_servers: str = "127.0.0.1:9092"
    kafka_client_id: str = "recon-outbox-publisher"
    kafka_publish_timeout: float = 5.0
    kafka_retry_limit: int = 3
    kafka_topic_partitions: int = 3
    kafka_replication_factor: int = 1

    # Security, CORS, Session & Rate Limiting
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://127.0.0.1:5173,http://127.0.0.1:5174"
    session_secret: str = ""
    session_cookie_name: str = "recon_session"
    csrf_cookie_name: str = "recon_csrf"
    session_ttl_minutes: int = 480
    session_idle_minutes: int = 60
    cookie_secure: bool | None = None
    cookie_samesite: str = "lax"
    cookie_domain: str | None = None
    trusted_proxies: str = ""

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    rate_limit_window_seconds: int = 60
    rate_limit_login_max: int = 10
    rate_limit_sensitive_max: int = 30

    # AUREN External Commerce Integration
    auren_api_url: str = ""
    auren_service_token: str = ""
    auren_request_timeout: float = 5.0
    auren_missing_order_grace_seconds: int = 0

    # MCP Read-Only Tooling Integration (Milestone 4.1)
    mcp_mode: str = "disabled"  # disabled | stdio
    mcp_tool_timeout_seconds: float = 5.0

    # Multi-Provider Free-First LLM Gateway (Milestone 4.4)
    llm_routing_enabled: bool = True
    llm_primary_provider: str = "openrouter"  # openrouter | groq | gemini
    llm_fallback_providers: str = ""
    llm_allow_paid_fallback: bool = False
    llm_max_requests_per_investigation: int = 8
    llm_max_retries_per_provider: int = 1
    llm_timeout_seconds: float = 20.0
    llm_max_output_tokens: int = 2048
    llm_provider_cooldown_seconds: float = 60.0

    model_config = {"env_prefix": "RECON_"}

    def parse_cors_origins(self) -> list[str]:
        origins = [o.strip().rstrip("/") for o in (self.cors_origins or "").split(",") if o.strip()]
        return origins

    def is_cookie_secure(self) -> bool:
        if self.cookie_secure is not None:
            return bool(self.cookie_secure)
        return self.environment == "PRODUCTION"

    @model_validator(mode="after")
    def validate_all_settings(self) -> "Settings":
        env = (self.environment or "").strip().upper()
        if env not in SUPPORTED_ENVIRONMENTS:
            raise ValueError(
                f"Unsupported RECON_ENVIRONMENT '{self.environment}'. Must be one of {SUPPORTED_ENVIRONMENTS}."
            )
        self.environment = env

        role = (self.runtime_role or "all").strip().lower()
        if role not in ("all", "api", "worker"):
            raise ValueError(
                f"Unsupported RECON_RUNTIME_ROLE '{self.runtime_role}'. Must be 'all', 'api', or 'worker'."
            )
        self.runtime_role = role

        mode = self.database_mode.strip().lower()
        if mode not in ("sqlite", "postgresql"):
            raise ValueError(
                f"Unsupported RECON_DATABASE_MODE '{self.database_mode}'. Must be 'sqlite' or 'postgresql'."
            )
        self.database_mode = mode

        url = (self.database_url or "").strip()
        if mode == "postgresql":
            if not url or not url.startswith(
                ("postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")
            ):
                raise ValueError(
                    "RECON_DATABASE_MODE='postgresql' requires a valid PostgreSQL RECON_DATABASE_URL "
                    "(e.g. postgresql+psycopg://user:pass@host:5432/recon). Refusing to fall back to SQLite."
                )
        elif not url.startswith("sqlite"):
            raise ValueError(
                f"RECON_DATABASE_MODE='sqlite' requires a sqlite RECON_DATABASE_URL, got '{url.split(':', 1)[0]}'."
            )

        eb_mode = self.event_bus_mode.strip().lower()
        if eb_mode not in ("simulated", "kafka"):
            raise ValueError(
                f"Unsupported RECON_EVENT_BUS_MODE '{self.event_bus_mode}'. Must be 'simulated' or 'kafka'."
            )
        self.event_bus_mode = eb_mode

        mcp_mode = (self.mcp_mode or "disabled").strip().lower()
        if mcp_mode not in ("disabled", "stdio"):
            raise ValueError(
                f"Unsupported RECON_MCP_MODE '{self.mcp_mode}'. Must be 'disabled' or 'stdio'."
            )
        self.mcp_mode = mcp_mode

        supported_providers = ("openrouter", "groq", "gemini")
        prim = (self.llm_primary_provider or "openrouter").strip().lower()
        if prim not in supported_providers:
            raise ValueError(
                f"Unsupported RECON_LLM_PRIMARY_PROVIDER '{self.llm_primary_provider}'. Must be one of {supported_providers}."
            )
        self.llm_primary_provider = prim
        for fb in (self.llm_fallback_providers or "").split(","):
            fb_clean = fb.strip().lower()
            if fb_clean and fb_clean not in supported_providers:
                raise ValueError(
                    f"Unsupported fallback provider '{fb_clean}' in RECON_LLM_FALLBACK_PROVIDERS."
                )
        if eb_mode == "kafka":
            if not (self.kafka_bootstrap_servers or "").strip():
                raise ValueError(
                    "RECON_EVENT_BUS_MODE='kafka' requires RECON_KAFKA_BOOTSTRAP_SERVERS."
                )
            if self.kafka_publish_timeout <= 0:
                raise ValueError("RECON_KAFKA_PUBLISH_TIMEOUT must be > 0.")
            if self.kafka_retry_limit < 1:
                raise ValueError("RECON_KAFKA_RETRY_LIMIT must be >= 1.")

        origins = self.parse_cors_origins()
        for orig in origins:
            if orig == "*":
                raise ValueError(
                    "Wildcard '*' in RECON_CORS_ORIGINS is forbidden when credentialed sessions are enabled."
                )
            if not orig.startswith(("http://", "https://")):
                raise ValueError(
                    f"Invalid CORS origin '{orig}'. Origins must use http:// or https://."
                )

        for raw_proxy in (self.trusted_proxies or "").split(","):
            proxy_item = raw_proxy.strip()
            if proxy_item:
                try:
                    ipaddress.ip_network(proxy_item, strict=False)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid IP/CIDR '{proxy_item}' in RECON_TRUSTED_PROXIES."
                    ) from exc

        if env == "PRODUCTION":
            if mode != "postgresql":
                raise ValueError("PRODUCTION requires RECON_DATABASE_MODE='postgresql'. SQLite is rejected.")
            if eb_mode != "kafka":
                raise ValueError("PRODUCTION requires RECON_EVENT_BUS_MODE='kafka'. Simulated bus is rejected.")
            if self.seed_demo_on_startup:
                raise ValueError("PRODUCTION requires RECON_SEED_DEMO_ON_STARTUP=false.")
            if self.debug:
                raise ValueError("PRODUCTION requires RECON_DEBUG=false.")
            if not origins:
                raise ValueError("PRODUCTION requires an explicit RECON_CORS_ORIGINS allowlist.")
            if self.cookie_secure is False:
                raise ValueError("PRODUCTION requires Secure session cookies (RECON_COOKIE_SECURE=true).")
            if len((self.session_secret or "").strip()) < 32:
                raise ValueError(
                    "PRODUCTION requires RECON_SESSION_SECRET with at least 32 characters."
                )
            if self.bootstrap_admin_password is not None:
                pw = self.bootstrap_admin_password.strip()
                if len(pw) < 12 or pw.lower() in UNSAFE_PASSWORDS:
                    raise ValueError(
                        "PRODUCTION rejects weak or default RECON_BOOTSTRAP_ADMIN_PASSWORD."
                    )
            auren_url = (self.auren_api_url or "").strip()
            parsed_auren = urlsplit(auren_url)
            if parsed_auren.scheme.lower() != "https" or not parsed_auren.netloc:
                raise ValueError(
                    "PRODUCTION requires an HTTPS RECON_AUREN_API_URL (e.g. https://auren.internal)."
                )
            auren_tok = (self.auren_service_token or "").strip()
            if len(auren_tok) < 16 or auren_tok.lower() in UNSAFE_PASSWORDS or auren_tok.lower() in ("dev-token", "test-token"):
                raise ValueError(
                    "PRODUCTION requires a non-default RECON_AUREN_SERVICE_TOKEN of at least 16 characters."
                )
        return self

    def safe_database_url(self) -> str:
        """Return database URL with any password masked for safe logging."""
        parts = urlsplit(self.database_url)
        if parts.password:
            netloc = f"{parts.username or ''}:***@{parts.hostname or ''}"
            if parts.port:
                netloc = f"{netloc}:{parts.port}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        return self.database_url


settings = Settings()
