"""Provider adapters for free-first multi-provider LLM routing (OpenRouter, Groq, Gemini)."""

import os
import time
from dataclasses import dataclass

import httpx


DEFAULT_OPENROUTER_MODEL = "meta-llama/llama-3.3-70b-instruct:free"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


@dataclass
class ProviderCallResult:
    ok: bool
    provider: str
    model: str
    text: str = ""
    latency_ms: float = 0.0
    token_usage: dict | None = None
    failure_classification: str | None = None  # AUTH_ERROR | INVALID_REQUEST | RATE_LIMIT | TRANSIENT_ERROR | PAID_BLOCKED
    error: str | None = None
    retry_after_seconds: float | None = None
    retriable: bool = False


def redact_secrets(text: str) -> str:
    cleaned = text or ""
    for env_name in ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.getenv(env_name)
        if val and val in cleaned:
            cleaned = cleaned.replace(val, "[REDACTED]")
    return cleaned


class OpenAICompatibleProviderAdapter:
    """Adapter for OpenAI-compatible chat completion APIs (OpenRouter, Groq)."""

    def __init__(
        self,
        *,
        name: str,
        endpoint_url: str,
        api_key_env: str,
        model_env: str,
        default_model: str,
        extra_headers: dict[str, str] | None = None,
    ):
        self.name = name
        self.endpoint_url = endpoint_url
        self.api_key_env = api_key_env
        self.model_env = model_env
        self.default_model = default_model
        self.extra_headers = extra_headers or {}

    def get_api_key(self) -> str | None:
        val = os.getenv(self.api_key_env)
        return val.strip() if val and val.strip() else None

    def get_model(self) -> str:
        val = os.getenv(self.model_env)
        return val.strip() if val and val.strip() else self.default_model

    def is_paid_model(self, model_name: str) -> bool:
        if self.name == "openrouter":
            return not model_name.endswith(":free")
        return False

    def generate_json(
        self,
        *,
        prompt: str,
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> ProviderCallResult:
        api_key = self.get_api_key()
        model_name = self.get_model()
        if not api_key:
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                failure_classification="MISSING_CREDENTIALS",
                error=f"{self.api_key_env} is not configured.",
                retriable=False,
            )
        if not model_name or model_name.startswith("your_selected_"):
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                failure_classification="UNSUPPORTED_MODEL",
                error=f"{self.model_env} '{model_name}' is not a valid model ID.",
                retriable=False,
            )

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        body = {
            "model": model_name,
            "messages": [
                {
                    "role": "system",
                    "content": "Return valid JSON matching the requested schema only.",
                },
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max_output_tokens,
            "temperature": 0.1,
        }
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                resp = client.post(self.endpoint_url, json=body, headers=headers)
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
        except httpx.TimeoutException:
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=round((time.perf_counter() - t0) * 1000, 3),
                failure_classification="TRANSIENT_ERROR",
                error=f"{self.name} request timed out after {timeout_seconds}s.",
                retriable=True,
            )
        except Exception as exc:
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=round((time.perf_counter() - t0) * 1000, 3),
                failure_classification="TRANSIENT_ERROR",
                error=redact_secrets(f"{self.name} request error: {type(exc).__name__}"),
                retriable=True,
            )

        if resp.status_code in (401, 403):
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=latency_ms,
                failure_classification="INVALID_CREDENTIALS",
                error=f"{self.name} authentication failed (HTTP {resp.status_code}).",
                retriable=False,
            )
        if resp.status_code == 404:
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=latency_ms,
                failure_classification="UNSUPPORTED_MODEL",
                error=f"{self.name} model '{model_name}' not found (HTTP 404).",
                retriable=False,
            )
        if resp.status_code in (400, 422):
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=latency_ms,
                failure_classification="INVALID_REQUEST",
                error=f"{self.name} rejected request (HTTP {resp.status_code}).",
                retriable=False,
            )
        if resp.status_code == 429:
            ra_raw = resp.headers.get("Retry-After")
            try:
                retry_after = float(ra_raw) if ra_raw else None
            except ValueError:
                retry_after = None
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=latency_ms,
                failure_classification="RATE_LIMIT",
                error=f"{self.name} rate limited (HTTP 429).",
                retry_after_seconds=retry_after,
                retriable=True,
            )
        if resp.status_code >= 500:
            return ProviderCallResult(
                ok=False,
                provider=self.name,
                model=model_name,
                latency_ms=latency_ms,
                failure_classification="TRANSIENT_ERROR",
                error=f"{self.name} server error (HTTP {resp.status_code}).",
                retriable=True,
            )

        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices:
            content = str((choices[0].get("message") or {}).get("content") or "")
        return ProviderCallResult(
            ok=True,
            provider=self.name,
            model=model_name,
            text=content or "{}",
            latency_ms=latency_ms,
            token_usage=data.get("usage"),
        )


def build_default_adapters() -> dict[str, OpenAICompatibleProviderAdapter]:
    return {
        "openrouter": OpenAICompatibleProviderAdapter(
            name="openrouter",
            endpoint_url="https://openrouter.ai/api/v1/chat/completions",
            api_key_env="OPENROUTER_API_KEY",
            model_env="OPENROUTER_MODEL",
            default_model=DEFAULT_OPENROUTER_MODEL,
            extra_headers={"HTTP-Referer": "https://recon.internal", "X-Title": "RECON"},
        ),
        "groq": OpenAICompatibleProviderAdapter(
            name="groq",
            endpoint_url="https://api.groq.com/openai/v1/chat/completions",
            api_key_env="GROQ_API_KEY",
            model_env="GROQ_MODEL",
            default_model=DEFAULT_GROQ_MODEL,
        ),
    }
