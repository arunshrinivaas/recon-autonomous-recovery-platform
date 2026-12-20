import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Type, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from backend.app.config import settings
from backend.app.services.llm_providers import (
    DEFAULT_GEMINI_MODEL,
    ProviderCallResult,
    build_default_adapters,
    redact_secrets,
)
from backend.app.services.observability import metrics

if "pytest" not in sys.modules:
    load_dotenv("backend/.env", override=False)

logger = logging.getLogger("recon.model_gateway")

T = TypeVar("T", bound=BaseModel)


@dataclass
class GatewayConfig:
    primary_provider: str = os.getenv("RECON_PRIMARY_PROVIDER", "google-gemini")
    primary_model: str = os.getenv("RECON_PRIMARY_MODEL", "gemini-3.5-flash-lite")
    fallback_provider: str = os.getenv("RECON_FALLBACK_PROVIDER", "google-gemini")
    fallback_model: str = os.getenv("RECON_FALLBACK_MODEL", "gemini-2.0-flash-lite")
    timeout_seconds: float = float(os.getenv("RECON_MODEL_TIMEOUT", "12.0"))
    max_retries: int = int(os.getenv("RECON_MODEL_MAX_RETRIES", "2"))
    base_backoff_seconds: float = 0.5
    token_budget: int = int(os.getenv("RECON_MODEL_TOKEN_BUDGET", "4096"))
    embedding_model: str = os.getenv("RECON_EMBEDDING_MODEL", "gemini-embedding-001")
    embedding_dimensions: int = int(os.getenv("RECON_EMBEDDING_DIMENSIONS", "768"))
    embedding_batch_size: int = int(os.getenv("RECON_EMBEDDING_BATCH_SIZE", "32"))
    circuit_failure_threshold: int = 3
    circuit_reset_seconds: float = 60.0
    max_requests_per_investigation: int = settings.llm_max_requests_per_investigation
    max_retries_per_provider: int = settings.llm_max_retries_per_provider
    allow_paid_fallback: bool = settings.llm_allow_paid_fallback
    cooldown_seconds: float = settings.llm_provider_cooldown_seconds


@dataclass
class ModelResponse:
    available: bool
    provider: str | None
    model: str | None
    output: BaseModel | None
    error: str | None = None
    attempts: list[dict] = field(default_factory=list)
    token_usage: dict | None = None
    provenance: str = "DETERMINISTIC_FALLBACK"
    fallback_status: str = "DETERMINISTIC_FALLBACK"  # PRIMARY_ONLY | FALLBACK_SUCCEEDED | DETERMINISTIC_FALLBACK


@dataclass
class EmbeddingResponse:
    available: bool
    provider: str | None
    model: str | None
    dimensions: int
    embeddings: list[list[float]]
    error: str | None = None


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, reset_seconds: float = 60.0):
        self.failure_threshold = failure_threshold
        self.reset_seconds = reset_seconds
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "CLOSED"
        if time.monotonic() - self.opened_at >= self.reset_seconds:
            return "HALF_OPEN"
        return "OPEN"

    def allow_request(self) -> bool:
        return self.state != "OPEN"

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = time.monotonic()


class ModelGateway:
    """Provider-independent model gateway with retries, backoff, circuit breaker & schema validation."""

    def __init__(self, config: GatewayConfig | None = None):
        self.config = config or GatewayConfig()
        self.circuit = CircuitBreaker(
            failure_threshold=self.config.circuit_failure_threshold,
            reset_seconds=self.config.circuit_reset_seconds,
        )
        self.embedding_circuit = CircuitBreaker(
            failure_threshold=self.config.circuit_failure_threshold,
            reset_seconds=self.config.circuit_reset_seconds,
        )
        self.adapters = build_default_adapters()
        self.provider_circuits: dict[str, CircuitBreaker] = {
            name: CircuitBreaker(
                failure_threshold=self.config.circuit_failure_threshold,
                reset_seconds=self.config.circuit_reset_seconds,
            )
            for name in ("openrouter", "groq", "gemini")
        }
        self.provider_cooldowns: dict[str, float] = {}
        self._provider_last_call: dict[str, float] = {}
        self.last_failure_by_provider: dict[str, str | None] = {}
        self.last_investigation_mode: str | None = None
        self._usage_date: str = date.today().isoformat()
        self.daily_usage: dict[str, dict[str, int]] = {}

    def record_provider_outcome(
        self,
        *,
        provider: str,
        model: str | None = None,
        ok: bool,
        failure_classification: str | None = None,
        token_usage: dict | None = None,
    ) -> None:
        metrics.inc(
            "recon_llm_requests_total",
            labels={"provider": provider, "model": model or "unknown", "outcome": "ok" if ok else "error"},
        )
        if ok:
            self.last_failure_by_provider[provider] = None
            if isinstance(token_usage, dict):
                tot = int(token_usage.get("total_tokens") or 0)
                if tot > 0:
                    metrics.inc("recon_llm_tokens_total", amount=tot, labels={"provider": provider, "model": model or "unknown"})
        else:
            cat = failure_classification or "PROVIDER_ERROR"
            self.last_failure_by_provider[provider] = cat
            metrics.inc("recon_llm_errors_total", labels={"provider": provider, "status": cat})
            if cat == "RATE_LIMIT":
                metrics.inc("recon_llm_rate_limits_total", labels={"provider": provider})

    def get_provider_health(self) -> dict:
        provider = (settings.llm_primary_provider or "openrouter").strip().lower()
        adapter = self.adapters.get(provider)
        if provider in ("openrouter", "groq") and adapter is not None:
            model_name = adapter.get_model()
            creds_ok = bool(adapter.get_api_key())
            paid_blocked = (not settings.llm_allow_paid_fallback) and adapter.is_paid_model(model_name)
        else:
            model_name = os.getenv("GEMINI_MODEL") or self.config.primary_model
            creds_ok = bool(self._get_api_key())
            paid_blocked = False

        cb = self.provider_circuits.get(provider) or self.circuit
        cb_state = cb.state
        until = self.provider_cooldowns.get(provider)
        now = time.monotonic()
        cooldown_rem = round(max(0.0, until - now), 1) if until is not None and until > now else 0.0
        cooldown_active = cooldown_rem > 0.0
        available = (
            bool(settings.llm_routing_enabled)
            and creds_ok
            and not paid_blocked
            and cb_state != "OPEN"
            and not cooldown_active
        )
        today = date.today().isoformat()
        usage = self.daily_usage.get(provider, {"requests": 0, "total_tokens": 0}) if self._usage_date == today else {"requests": 0, "total_tokens": 0}
        return {
            "active_provider": provider,
            "active_model": model_name,
            "routing_enabled": bool(settings.llm_routing_enabled),
            "credentials_configured": creds_ok,
            "provider_available": available,
            "circuit_state": cb_state,
            "cooldown_active": cooldown_active,
            "cooldown_remaining_seconds": cooldown_rem,
            "daily_usage": dict(usage),
            "last_failure_category": self.last_failure_by_provider.get(provider),
            "last_investigation_mode": self.last_investigation_mode,
            "ai_mode": "LIVE_AI" if available else "DETERMINISTIC_FALLBACK",
        }

    def _record_usage(self, provider: str, token_usage: dict | None) -> None:
        today = date.today().isoformat()
        if today != self._usage_date:
            self._usage_date = today
            self.daily_usage = {}
        bucket = self.daily_usage.setdefault(provider, {"requests": 0, "total_tokens": 0})
        bucket["requests"] += 1
        if isinstance(token_usage, dict):
            bucket["total_tokens"] += int(token_usage.get("total_tokens") or 0)

    def _in_cooldown(self, provider: str) -> bool:
        until = self.provider_cooldowns.get(provider)
        return until is not None and time.monotonic() < until

    def _set_cooldown(self, provider: str, retry_after: float | None = None) -> None:
        raw = retry_after if retry_after is not None else self.config.cooldown_seconds
        dur = min(max(float(raw), 1.0), 300.0)
        self.provider_cooldowns[provider] = time.monotonic() + dur

    def _build_provider_route(self) -> list[str]:
        if not settings.llm_routing_enabled:
            return ["gemini"]
        raw = [settings.llm_primary_provider] + [
            p.strip().lower() for p in (settings.llm_fallback_providers or "").split(",") if p.strip()
        ]
        route: list[str] = []
        for p in raw:
            if p in ("openrouter", "groq", "gemini") and p not in route:
                route.append(p)
        return route or ["gemini"]

    def _get_api_key(self) -> str | None:
        return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    def generate_structured(
        self, prompt: str, response_schema: Type[T]
    ) -> ModelResponse:
        if not self.circuit.allow_request():
            return ModelResponse(
                available=False,
                provider=None,
                model=None,
                output=None,
                error="Model circuit breaker is OPEN; continuing with deterministic analysis.",
                provenance="DETERMINISTIC_FALLBACK",
            )

        bounded_prompt = prompt[: self.config.token_budget * 4]
        route = self._build_provider_route()
        attempts: list[dict] = []
        total_requests = 0
        max_total = max(1, int(self.config.max_requests_per_investigation))
        last_error = "No configured LLM providers available; continuing with deterministic analysis."

        for provider_name in route:
            if total_requests >= max_total:
                break
            cb = self.provider_circuits.setdefault(
                provider_name,
                CircuitBreaker(
                    failure_threshold=self.config.circuit_failure_threshold,
                    reset_seconds=self.config.circuit_reset_seconds,
                ),
            )
            if not cb.allow_request() or self._in_cooldown(provider_name):
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": None,
                        "attempt": 0,
                        "latency_ms": 0.0,
                        "failure_classification": "COOLDOWN_OR_CIRCUIT_OPEN",
                        "fallback_reason": "Provider in cooldown or circuit OPEN",
                    }
                )
                continue

            if provider_name in ("openrouter", "groq"):
                adapter = self.adapters[provider_name]
                model_name = adapter.get_model()
                if not adapter.get_api_key():
                    attempts.append(
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "attempt": 0,
                            "latency_ms": 0.0,
                            "failure_classification": "MISSING_CREDENTIALS",
                            "fallback_reason": f"{adapter.api_key_env} not configured",
                        }
                    )
                    continue
                if not self.config.allow_paid_fallback and adapter.is_paid_model(model_name):
                    attempts.append(
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "attempt": 0,
                            "latency_ms": 0.0,
                            "failure_classification": "PAID_BLOCKED",
                            "fallback_reason": "Paid model blocked by RECON_LLM_ALLOW_PAID_FALLBACK=false",
                        }
                    )
                    continue

                max_att = max(1, int(self.config.max_retries_per_provider) + 1)
                for att in range(1, max_att + 1):
                    if total_requests >= max_total:
                        break
                    total_requests += 1
                    res: ProviderCallResult = adapter.generate_json(
                        prompt=bounded_prompt,
                        timeout_seconds=settings.llm_timeout_seconds,
                        max_output_tokens=settings.llm_max_output_tokens,
                    )
                    self._record_usage(provider_name, res.token_usage)
                    if res.ok:
                        try:
                            parsed = self._validate_output(res.text, response_schema)
                            cb.record_success()
                            self.circuit.record_success()
                            attempts.append(
                                {
                                    "provider": provider_name,
                                    "model": res.model,
                                    "attempt": att,
                                    "latency_ms": res.latency_ms,
                                    "token_usage": res.token_usage,
                                    "failure_classification": None,
                                }
                            )
                            return ModelResponse(
                                available=True,
                                provider=provider_name,
                                model=res.model,
                                output=parsed,
                                attempts=attempts,
                                token_usage=res.token_usage,
                                provenance="LIVE_AI_INVESTIGATION",
                                fallback_status="PRIMARY_ONLY" if provider_name == route[0] else "FALLBACK_SUCCEEDED",
                            )
                        except (ValidationError, json.JSONDecodeError) as val_err:
                            last_error = f"Structured output validation failed: {val_err}"
                            attempts.append(
                                {
                                    "provider": provider_name,
                                    "model": res.model,
                                    "attempt": att,
                                    "latency_ms": res.latency_ms,
                                    "failure_classification": "SCHEMA_VALIDATION_ERROR",
                                    "fallback_reason": last_error,
                                }
                            )
                    else:
                        last_error = res.error or "Provider failed"
                        attempts.append(
                            {
                                "provider": provider_name,
                                "model": res.model,
                                "attempt": att,
                                "latency_ms": res.latency_ms,
                                "failure_classification": res.failure_classification,
                                "fallback_reason": last_error,
                            }
                        )
                        if res.failure_classification == "RATE_LIMIT":
                            self._set_cooldown(provider_name, res.retry_after_seconds)
                        elif res.failure_classification in ("INVALID_CREDENTIALS", "UNSUPPORTED_MODEL"):
                            self._set_cooldown(provider_name, 300.0)
                        if not res.retriable:
                            break
                cb.record_failure()
                continue

            # Gemini provider path
            api_key = self._get_api_key()
            if not api_key:
                attempts.append(
                    {
                        "provider": "gemini",
                        "model": os.getenv("GEMINI_MODEL") or self.config.primary_model,
                        "attempt": 0,
                        "latency_ms": 0.0,
                        "failure_classification": "MISSING_CREDENTIALS",
                        "fallback_reason": "GEMINI_API_KEY not configured",
                    }
                )
                continue

            gemini_models = [os.getenv("GEMINI_MODEL") or self.config.primary_model]
            if self.config.fallback_model and self.config.fallback_model not in gemini_models:
                gemini_models.append(self.config.fallback_model)

            for model_name in gemini_models:
                for att in range(self.config.max_retries + 1):
                    if total_requests >= max_total:
                        break
                    total_requests += 1
                    t0 = time.perf_counter()
                    try:
                        raw_text = self._invoke_google_genai(
                            api_key=api_key,
                            model_name=model_name,
                            prompt=bounded_prompt,
                        )
                        lat_ms = round((time.perf_counter() - t0) * 1000, 3)
                        parsed = self._validate_output(raw_text, response_schema)
                        self._record_usage("gemini", None)
                        cb.record_success()
                        self.circuit.record_success()
                        attempts.append(
                            {
                                "provider": "gemini",
                                "model": model_name,
                                "attempt": att + 1,
                                "latency_ms": lat_ms,
                                "failure_classification": None,
                            }
                        )
                        return ModelResponse(
                            available=True,
                            provider="google-gemini",
                            model=model_name,
                            output=parsed,
                            attempts=attempts,
                            provenance="LIVE_AI_INVESTIGATION",
                            fallback_status="PRIMARY_ONLY" if provider_name == route[0] else "FALLBACK_SUCCEEDED",
                        )
                    except (ValidationError, json.JSONDecodeError) as val_err:
                        lat_ms = round((time.perf_counter() - t0) * 1000, 3)
                        last_error = f"Structured output validation failed: {val_err}"
                        logger.warning("%s (%s)", last_error, model_name)
                        attempts.append(
                            {
                                "provider": "gemini",
                                "model": model_name,
                                "attempt": att + 1,
                                "latency_ms": lat_ms,
                                "failure_classification": "SCHEMA_VALIDATION_ERROR",
                                "fallback_reason": last_error,
                            }
                        )
                    except Exception as exc:
                        lat_ms = round((time.perf_counter() - t0) * 1000, 3)
                        last_error = redact_secrets(str(exc))
                        logger.warning(
                            "Model call failed (%s attempt %d): %s",
                            model_name,
                            att + 1,
                            last_error,
                        )
                        is_invalid_cred = "401" in last_error or "403" in last_error or "API_KEY_INVALID" in last_error
                        is_unsupported = "404" in last_error or "NOT_FOUND" in last_error
                        cls_name = (
                            "INVALID_CREDENTIALS"
                            if is_invalid_cred
                            else "UNSUPPORTED_MODEL"
                            if is_unsupported
                            else "TRANSIENT_ERROR"
                        )
                        attempts.append(
                            {
                                "provider": "gemini",
                                "model": model_name,
                                "attempt": att + 1,
                                "latency_ms": lat_ms,
                                "failure_classification": cls_name,
                                "fallback_reason": last_error,
                            }
                        )
                        if is_invalid_cred:
                            self._set_cooldown("gemini", 300.0)
                            break
                        if is_unsupported:
                            break
                    if att < self.config.max_retries:
                        time.sleep(self.config.base_backoff_seconds * (2**att))
            cb.record_failure()

        self.circuit.record_failure()
        return ModelResponse(
            available=False,
            provider=None,
            model=None,
            output=None,
            error=redact_secrets(last_error),
            attempts=attempts,
            provenance="DETERMINISTIC_FALLBACK",
            fallback_status="DETERMINISTIC_FALLBACK",
        )

    def _invoke_google_genai(
        self, *, api_key: str, model_name: str, prompt: str
    ) -> str:
        from google import genai

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "max_output_tokens": min(self.config.token_budget, 2048),
            },
        )
        return response.text or "{}"

    def _validate_output(self, raw_text: str, schema: Type[T]) -> T:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            cleaned = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:])
        return schema.model_validate_json(cleaned)

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> EmbeddingResponse:
        if not texts:
            return EmbeddingResponse(
                available=True,
                provider=self.config.primary_provider,
                model=self.config.embedding_model,
                dimensions=self.config.embedding_dimensions,
                embeddings=[],
            )

        if not self.embedding_circuit.allow_request():
            return EmbeddingResponse(
                available=False,
                provider=None,
                model=self.config.embedding_model,
                dimensions=self.config.embedding_dimensions,
                embeddings=[],
                error="Embedding circuit breaker is OPEN; skipping vector generation.",
            )

        api_key = self._get_api_key()
        if not api_key:
            return EmbeddingResponse(
                available=False,
                provider=None,
                model=self.config.embedding_model,
                dimensions=self.config.embedding_dimensions,
                embeddings=[],
                error="No model API key configured; embedding provider unavailable.",
            )

        batch_size = max(1, min(self.config.embedding_batch_size, 32))
        all_vectors: list[list[float]] = []
        last_error = "Embedding invocation failed"

        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            batch_vectors: list[list[float]] | None = None
            for attempt in range(self.config.max_retries + 1):
                try:
                    batch_vectors = self._invoke_google_embeddings(
                        api_key=api_key,
                        model_name=self.config.embedding_model,
                        texts=batch,
                        dimensions=self.config.embedding_dimensions,
                        task_type=task_type,
                    )
                    if len(batch_vectors) != len(batch):
                        raise ValueError(
                            f"Expected {len(batch)} embeddings, got {len(batch_vectors)}"
                        )
                    break
                except Exception as exc:
                    err_str = str(exc)
                    if api_key and api_key in err_str:
                        err_str = err_str.replace(api_key, "[REDACTED]")
                    last_error = err_str
                    is_rate_limit = "429" in err_str or "rate" in err_str.lower() or "quota" in err_str.lower()
                    logger.warning(
                        "Embedding call failed (%s attempt %d, rate_limit=%s): %s",
                        self.config.embedding_model,
                        attempt + 1,
                        is_rate_limit,
                        err_str,
                    )
                    if attempt < self.config.max_retries:
                        delay = self.config.base_backoff_seconds * (2**attempt)
                        if is_rate_limit:
                            delay *= 2
                        time.sleep(delay)

            if batch_vectors is None:
                self.embedding_circuit.record_failure()
                return EmbeddingResponse(
                    available=False,
                    provider=None,
                    model=self.config.embedding_model,
                    dimensions=self.config.embedding_dimensions,
                    embeddings=[],
                    error=last_error,
                )
            all_vectors.extend(batch_vectors)

        self.embedding_circuit.record_success()
        return EmbeddingResponse(
            available=True,
            provider=self.config.primary_provider,
            model=self.config.embedding_model,
            dimensions=self.config.embedding_dimensions,
            embeddings=all_vectors,
        )

    def _invoke_google_embeddings(
        self,
        *,
        api_key: str,
        model_name: str,
        texts: list[str],
        dimensions: int,
        task_type: str,
    ) -> list[list[float]]:
        from google import genai
        from google.genai import types

        timeout_ms = max(1000, int(self.config.timeout_seconds * 1000))
        client = genai.Client(api_key=api_key, http_options={"timeout": timeout_ms})
        response = client.models.embed_content(
            model=model_name,
            contents=texts,
            config=types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=dimensions,
            ),
        )
        return [[float(v) for v in emb.values] for emb in (response.embeddings or [])]


model_gateway = ModelGateway()
