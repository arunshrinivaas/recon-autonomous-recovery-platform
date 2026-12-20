"""Custom Google ADK BaseLlm adapter for OpenAI-compatible providers (OpenRouter, Groq)."""

import asyncio
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from backend.app.services.llm_providers import redact_secrets

_PACING_LOCK = threading.Lock()


@dataclass
class AdkRunBudget:
    """Shared per-investigation request budget, token counter, and attempt log for ADK Runner."""

    max_requests: int = 8
    max_retries_per_request: int = 1
    requests_used: int = 0
    rate_limit_hits: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    attempts: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None
    last_failure_classification: str | None = None

    def token_usage_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


def _extract_system_instruction(sys_instr: Any) -> str:
    if not sys_instr:
        return ""
    if isinstance(sys_instr, str):
        return sys_instr
    parts = getattr(sys_instr, "parts", None)
    if parts:
        return "\n".join(str(getattr(p, "text", "") or "") for p in parts if getattr(p, "text", None))
    return str(sys_instr)


def _to_openai_messages(llm_request: LlmRequest) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    sys_text = _extract_system_instruction(
        getattr(getattr(llm_request, "config", None), "system_instruction", None)
    )
    if sys_text:
        messages.append({"role": "system", "content": sys_text})

    for content in llm_request.contents or []:
        role = "assistant" if content.role == "model" else "user"
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        tool_responses: list[dict[str, Any]] = []

        for part in content.parts or []:
            if getattr(part, "text", None):
                text_parts.append(part.text)
            elif getattr(part, "function_call", None):
                fc = part.function_call
                fc_id = getattr(fc, "id", None) or f"call_{uuid.uuid4().hex[:8]}"
                tool_calls.append(
                    {
                        "id": fc_id,
                        "type": "function",
                        "function": {
                            "name": fc.name,
                            "arguments": json.dumps(dict(fc.args or {})),
                        },
                    }
                )
            elif getattr(part, "function_response", None):
                fr = part.function_response
                fr_id = getattr(fr, "id", None) or f"call_{fr.name}"
                tool_responses.append(
                    {
                        "role": "tool",
                        "tool_call_id": fr_id,
                        "content": json.dumps(fr.response or {}),
                    }
                )

        if tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": "\n".join(text_parts) if text_parts else None,
                    "tool_calls": tool_calls,
                }
            )
        elif tool_responses:
            messages.extend(tool_responses)
        elif text_parts:
            messages.append({"role": role, "content": "\n".join(text_parts)})

    return messages


def _to_openai_tools(llm_request: LlmRequest) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for name, tool_obj in (llm_request.tools_dict or {}).items():
        decl = tool_obj._get_declaration() if hasattr(tool_obj, "_get_declaration") else None
        params: dict[str, Any] = {"type": "object", "properties": {}}
        if decl is not None:
            if getattr(decl, "parameters_json_schema", None):
                params = dict(decl.parameters_json_schema)
                params.pop("$schema", None)
            elif getattr(decl, "parameters", None) and getattr(decl.parameters, "properties", None):
                params = {
                    "type": "object",
                    "properties": {k: {"type": "string"} for k in decl.parameters.properties.keys()},
                }
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": getattr(decl, "description", "") or getattr(tool_obj, "description", "") or name,
                    "parameters": params,
                },
            }
        )
    return tools


def _classify_http_status(status_code: int, model_name: str) -> tuple[str, bool]:
    if status_code in (401, 403):
        return "INVALID_CREDENTIALS", False
    if status_code == 404 or (model_name and model_name.startswith("your_selected_")):
        return "UNSUPPORTED_MODEL", False
    if status_code == 429:
        return "RATE_LIMIT", False
    if status_code in (400, 422):
        return "INVALID_REQUEST", False
    if status_code >= 500:
        return "TRANSIENT_ERROR", True
    return "PROVIDER_ERROR", False


class OpenAICompatibleAdkLlm(BaseLlm):
    """Google ADK BaseLlm implementation for OpenRouter & Groq chat completions with tool calling."""

    provider_name: str
    endpoint_url: str
    api_key_env: str
    timeout_seconds: float = 20.0
    max_output_tokens: int = 2048
    budget: AdkRunBudget | None = Field(default=None, exclude=True)
    gateway: Any = Field(default=None, exclude=True)

    def _record_failure(
        self,
        *,
        classification: str,
        error_msg: str,
        attempt: int,
        latency_ms: float = 0.0,
        retry_after: float | None = None,
    ) -> None:
        if self.budget is not None:
            self.budget.last_failure_classification = classification
            self.budget.last_error = error_msg
            self.budget.attempts.append(
                {
                    "provider": self.provider_name,
                    "model": self.model,
                    "attempt": attempt,
                    "latency_ms": latency_ms,
                    "failure_classification": classification,
                    "fallback_reason": error_msg,
                }
            )
        if self.gateway is not None:
            self.gateway.record_provider_outcome(
                provider=self.provider_name,
                model=self.model,
                ok=False,
                failure_classification=classification,
            )
            cb = self.gateway.provider_circuits.get(self.provider_name)
            if classification in ("INVALID_CREDENTIALS", "UNSUPPORTED_MODEL"):
                self.gateway._set_cooldown(self.provider_name, 300.0)
                if cb is not None:
                    cb.record_failure()
            elif classification == "RATE_LIMIT":
                # Respect provider Retry-After without tripping auth/outage circuit breaker
                self.gateway._set_cooldown(self.provider_name, retry_after or 5.0)
            elif classification == "TRANSIENT_ERROR" and cb is not None:
                cb.record_failure()

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        api_key = (os.getenv(self.api_key_env) or "").strip()
        if not api_key:
            msg = f"{self.api_key_env} is not configured."
            self._record_failure(classification="MISSING_CREDENTIALS", error_msg=msg, attempt=0)
            yield LlmResponse(error_code="MISSING_CREDENTIALS", error_message=msg)
            return

        if not self.model or self.model.startswith("your_selected_"):
            msg = f"Invalid model '{self.model}' for {self.provider_name}."
            self._record_failure(classification="UNSUPPORTED_MODEL", error_msg=msg, attempt=0)
            yield LlmResponse(error_code="UNSUPPORTED_MODEL", error_message=msg)
            return

        if self.gateway is not None:
            if not self.gateway.config.allow_paid_fallback and self.provider_name == "openrouter" and not self.model.endswith(":free"):
                msg = "Paid model blocked by RECON_LLM_ALLOW_PAID_FALLBACK=false"
                self._record_failure(classification="PAID_BLOCKED", error_msg=msg, attempt=0)
                yield LlmResponse(error_code="PAID_BLOCKED", error_message=msg)
                return
            cb = self.gateway.provider_circuits.get(self.provider_name)
            if self.gateway._in_cooldown(self.provider_name) or (cb is not None and not cb.allow_request()):
                msg = f"Provider {self.provider_name} is in cooldown or circuit OPEN."
                self._record_failure(classification="COOLDOWN_OR_CIRCUIT_OPEN", error_msg=msg, attempt=0)
                yield LlmResponse(error_code="COOLDOWN_OR_CIRCUIT_OPEN", error_message=msg)
                return

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _to_openai_messages(llm_request),
            "max_tokens": self.max_output_tokens,
            "temperature": 0.1,
        }
        tools = _to_openai_tools(llm_request)
        if tools:
            payload["tools"] = tools

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if self.provider_name == "openrouter":
            headers["HTTP-Referer"] = "https://recon.internal"
            headers["X-Title"] = "RECON"

        max_attempts = 1 + (max(0, int(self.budget.max_retries_per_request)) if self.budget is not None else 0)
        data: dict[str, Any] | None = None

        for attempt in range(1, max_attempts + 1):
            if self.budget is not None and self.budget.requests_used >= self.budget.max_requests:
                msg = f"Investigation LLM request budget ({self.budget.max_requests}) exhausted."
                self._record_failure(classification="BUDGET_EXHAUSTED", error_msg=msg, attempt=0)
                yield LlmResponse(error_code="BUDGET_EXHAUSTED", error_message=msg)
                return

            # Bounded concurrency-safe pacing across concurrent investigations
            if self.gateway is not None:
                min_interval = float(os.getenv("RECON_LLM_MIN_REQUEST_INTERVAL_SECONDS", "1.5"))
                if min_interval > 0:
                    with _PACING_LOCK:
                        now = time.monotonic()
                        last_at = self.gateway._provider_last_call.get(self.provider_name, 0.0)
                        target_at = max(now, last_at + min_interval)
                        self.gateway._provider_last_call[self.provider_name] = target_at
                        wait_s = target_at - now
                    if wait_s > 0:
                        await asyncio.sleep(wait_s)

            if self.budget is not None:
                self.budget.requests_used += 1

            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    resp = await client.post(self.endpoint_url, json=payload, headers=headers)
                latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            except httpx.TimeoutException:
                latency_ms = round((time.perf_counter() - t0) * 1000, 3)
                msg = f"{self.provider_name} request timed out after {self.timeout_seconds}s."
                if attempt < max_attempts:
                    if self.budget is not None:
                        self.budget.attempts.append(
                            {
                                "provider": self.provider_name,
                                "model": self.model,
                                "attempt": attempt,
                                "latency_ms": latency_ms,
                                "failure_classification": "TRANSIENT_ERROR",
                                "fallback_reason": msg,
                            }
                        )
                    continue
                self._record_failure(
                    classification="TRANSIENT_ERROR",
                    error_msg=msg,
                    attempt=attempt,
                    latency_ms=latency_ms,
                )
                yield LlmResponse(error_code="TRANSIENT_ERROR", error_message=msg)
                return
            except Exception as exc:
                latency_ms = round((time.perf_counter() - t0) * 1000, 3)
                msg = redact_secrets(f"{self.provider_name} error: {type(exc).__name__}")
                if attempt < max_attempts:
                    if self.budget is not None:
                        self.budget.attempts.append(
                            {
                                "provider": self.provider_name,
                                "model": self.model,
                                "attempt": attempt,
                                "latency_ms": latency_ms,
                                "failure_classification": "TRANSIENT_ERROR",
                                "fallback_reason": msg,
                            }
                        )
                    continue
                self._record_failure(
                    classification="TRANSIENT_ERROR",
                    error_msg=msg,
                    attempt=attempt,
                    latency_ms=latency_ms,
                )
                yield LlmResponse(error_code="TRANSIENT_ERROR", error_message=msg)
                return

            if resp.status_code >= 400:
                classification, retriable = _classify_http_status(resp.status_code, self.model)
                retry_after = None
                if resp.status_code == 429:
                    if self.budget is not None:
                        self.budget.rate_limit_hits += 1
                    ra_raw = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                    try:
                        retry_after = float(ra_raw) if ra_raw else 5.0
                    except ValueError:
                        retry_after = 5.0
                msg = f"{self.provider_name} returned HTTP {resp.status_code}."
                # Respect bounded Retry-After on HTTP 429 (single bounded wait <= 15s)
                if resp.status_code == 429 and retry_after is not None and retry_after <= 15.0 and attempt < max_attempts:
                    if self.budget is not None:
                        self.budget.attempts.append(
                            {
                                "provider": self.provider_name,
                                "model": self.model,
                                "attempt": attempt,
                                "latency_ms": latency_ms,
                                "failure_classification": classification,
                                "fallback_reason": f"{msg} Waiting Retry-After={retry_after}s",
                            }
                        )
                    await asyncio.sleep(max(1.0, retry_after))
                    continue
                if retriable and attempt < max_attempts:
                    if self.budget is not None:
                        self.budget.attempts.append(
                            {
                                "provider": self.provider_name,
                                "model": self.model,
                                "attempt": attempt,
                                "latency_ms": latency_ms,
                                "failure_classification": classification,
                                "fallback_reason": msg,
                            }
                        )
                    continue
                self._record_failure(
                    classification=classification,
                    error_msg=msg,
                    attempt=attempt,
                    latency_ms=latency_ms,
                    retry_after=retry_after,
                )
                yield LlmResponse(error_code=classification, error_message=msg)
                return

            data = resp.json()
            break

        if data is None:
            yield LlmResponse(error_code="PROVIDER_ERROR", error_message="Empty provider response.")
            return

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        parts: list[types.Part] = []
        if msg.get("content"):
            parts.append(types.Part.from_text(text=str(msg["content"])))
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            p = types.Part.from_function_call(name=str(fn.get("name") or ""), args=args)
            if tc.get("id") and p.function_call is not None:
                p.function_call.id = str(tc["id"])
            parts.append(p)

        usage = data.get("usage") or {}
        prompt_tok = int(usage.get("prompt_tokens") or 0)
        comp_tok = int(usage.get("completion_tokens") or 0)
        total_tok = int(usage.get("total_tokens") or (prompt_tok + comp_tok))
        usage_dict = {
            "prompt_tokens": prompt_tok,
            "completion_tokens": comp_tok,
            "total_tokens": total_tok,
        }
        if self.budget is not None:
            self.budget.prompt_tokens += prompt_tok
            self.budget.completion_tokens += comp_tok
            self.budget.total_tokens += total_tok
            self.budget.attempts.append(
                {
                    "provider": self.provider_name,
                    "model": self.model,
                    "attempt": attempt,
                    "latency_ms": latency_ms,
                    "token_usage": usage_dict,
                    "failure_classification": None,
                }
            )
        if self.gateway is not None:
            self.gateway.record_provider_outcome(
                provider=self.provider_name,
                model=self.model,
                ok=True,
                token_usage=usage_dict,
            )
            cb = self.gateway.provider_circuits.get(self.provider_name)
            if cb is not None:
                cb.record_success()
            self.gateway.circuit.record_success()
            self.gateway._record_usage(self.provider_name, usage_dict)

        usage_meta = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt_tok,
            candidates_token_count=comp_tok,
            total_token_count=total_tok,
        )
        yield LlmResponse(
            model_version=self.model,
            content=types.Content(role="model", parts=parts),
            usage_metadata=usage_meta,
            turn_complete=True,
        )
