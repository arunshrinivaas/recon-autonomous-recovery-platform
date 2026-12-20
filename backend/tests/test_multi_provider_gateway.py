"""Milestone 4.4 Tests: Free-First Multi-Provider AI Gateway & ADK BaseLlm Adapter."""

import asyncio
import json

import httpx
from google.adk.agents import Agent
from google.adk.runners import InMemoryRunner
from google.genai import types
from pydantic import BaseModel

from backend.app.agents.adk_llm_adapter import OpenAICompatibleAdkLlm
from backend.app.config import Settings, settings
from backend.app.services.model_gateway import GatewayConfig, ModelGateway


class _DemoSchema(BaseModel):
    root_cause: str
    confidence: str


def test_paid_fallback_disabled_by_default():
    s = Settings()
    assert s.llm_allow_paid_fallback is False
    assert s.llm_primary_provider == "openrouter"
    assert s.llm_fallback_providers == ""


def test_openrouter_groq_gemini_routing_failover_and_quotas(monkeypatch):
    monkeypatch.setattr(settings, "llm_routing_enabled", True)
    monkeypatch.setattr(settings, "llm_primary_provider", "openrouter")
    monkeypatch.setattr(settings, "llm_fallback_providers", "groq,gemini")

    monkeypatch.setenv("OPENROUTER_API_KEY", "or_secret_key_12345")
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    monkeypatch.setenv("GROQ_API_KEY", "groq_secret_key_12345")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    gw = ModelGateway(
        GatewayConfig(
            max_requests_per_investigation=6,
            max_retries_per_provider=0,
            allow_paid_fallback=False,
        )
    )

    # 1. Paid OpenRouter model blocked when allow_paid_fallback=False -> fails over to Groq
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-4o")

    def _mock_post(self, url, json=None, headers=None):
        req = httpx.Request("POST", url)
        if "groq.com" in url:
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [{"message": {"content": '{"root_cause": "Lag", "confidence": "HIGH"}'}}],
                    "usage": {"total_tokens": 42},
                },
            )
        raise AssertionError(f"Unexpected call to paid OpenRouter model at {url}")

    monkeypatch.setattr(httpx.Client, "post", _mock_post)
    res = gw.generate_structured("Diagnose lag", _DemoSchema)
    assert res.available is True
    assert res.provider == "groq"
    assert res.provenance == "LIVE_AI_INVESTIGATION"
    assert res.token_usage == {"total_tokens": 42}
    assert any(a["failure_classification"] == "PAID_BLOCKED" for a in res.attempts)
    assert gw.daily_usage["groq"]["requests"] == 1

    # 2. Free OpenRouter 429 + Retry-After -> triggers cooldown & failover to Groq
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")

    def _mock_rate_limit(self, url, json=None, headers=None):
        req = httpx.Request("POST", url)
        if "openrouter.ai" in url:
            return httpx.Response(429, request=req, headers={"Retry-After": "30"}, json={"error": "rate limit"})
        return httpx.Response(
            200,
            request=req,
            json={
                "choices": [{"message": {"content": '{"root_cause": "Groq failover", "confidence": "MEDIUM"}'}}],
                "usage": {"total_tokens": 25},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", _mock_rate_limit)
    res2 = gw.generate_structured("Diagnose lag", _DemoSchema)
    assert res2.available is True
    assert res2.provider == "groq"
    assert gw._in_cooldown("openrouter") is True

    # 3. Auth failure (401) on Groq -> INVALID_CREDENTIALS, sets cooldown (no repeated retries), falls back to DETERMINISTIC_FALLBACK
    auth_calls = {"count": 0}

    def _mock_auth_fail(self, url, json=None, headers=None):
        auth_calls["count"] += 1
        req = httpx.Request("POST", url)
        return httpx.Response(401, request=req, json={"error": "invalid or_secret_key_12345 groq_secret_key_12345"})

    monkeypatch.setattr(httpx.Client, "post", _mock_auth_fail)
    res3 = gw.generate_structured("Diagnose lag", _DemoSchema)
    assert res3.available is False
    assert res3.provenance == "DETERMINISTIC_FALLBACK"
    assert res3.fallback_status == "DETERMINISTIC_FALLBACK"
    assert any(a["failure_classification"] == "INVALID_CREDENTIALS" for a in res3.attempts)
    assert "or_secret_key_12345" not in (res3.error or "")
    assert "groq_secret_key_12345" not in (res3.error or "")

    # Subsequent call skips Groq due to cooldown -> zero extra HTTP 401 retries
    prev_count = auth_calls["count"]
    res4 = gw.generate_structured("Diagnose lag again", _DemoSchema)
    assert res4.available is False
    assert auth_calls["count"] == prev_count

    # 4. Placeholder/unsupported model classification
    monkeypatch.setenv("GROQ_MODEL", "your_selected_groq_model_id")
    gw2 = ModelGateway(GatewayConfig(max_retries_per_provider=0))
    monkeypatch.setattr(settings, "llm_primary_provider", "groq")
    monkeypatch.setattr(settings, "llm_fallback_providers", "")
    res5 = gw2.generate_structured("Diagnose lag", _DemoSchema)
    assert res5.available is False
    assert any(a["failure_classification"] == "UNSUPPORTED_MODEL" for a in res5.attempts)


def test_embedding_isolation_never_routes_to_openrouter_or_groq(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or_key")
    monkeypatch.setenv("GROQ_API_KEY", "groq_key")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    gw = ModelGateway(GatewayConfig())
    emb = gw.embed_texts(["kafka lag"])
    assert emb.available is False
    assert emb.model == "gemini-embedding-001"
    assert emb.dimensions == 768


def test_adk_runner_multiturn_tool_calling_with_openai_compatible_adapter(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "groq_test_key_abc")
    turn_counter = {"n": 0}

    async def _mock_async_post(self, url, json=None, headers=None):
        req = httpx.Request("POST", url)
        turn_counter["n"] += 1
        if turn_counter["n"] == 1:
            # Turn 1: model requests tool call
            return httpx.Response(
                200,
                request=req,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_lag",
                                            "arguments": '{"topic": "recon.transactions.events"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )
        # Turn 2: model incorporates tool response into final answer
        msgs = json.get("messages") or []
        assert any(m.get("role") == "tool" and "120" in str(m.get("content")) for m in msgs)
        return httpx.Response(
            200,
            request=req,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Confirmed lag=120 on recon.transactions.events."}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_async_post)

    def lookup_lag(topic: str) -> dict:
        return {"topic": topic, "lag_count": 120}

    llm = OpenAICompatibleAdkLlm(
        model="llama-3.3-70b-versatile",
        provider_name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key_env="GROQ_API_KEY",
    )
    agent = Agent(
        name="adk_groq_test",
        model=llm,
        instruction="Call lookup_lag then summarize.",
        tools=[lookup_lag],
    )

    async def _run():
        runner = InMemoryRunner(agent=agent, app_name="test_m44_adk")
        sess = await runner.session_service.create_session(app_name="test_m44_adk", user_id="u1")
        tool_calls = []
        final_text = ""
        async for ev in runner.run_async(
            user_id="u1",
            session_id=sess.id,
            new_message=types.Content(role="user", parts=[types.Part.from_text(text="Check lag")]),
        ):
            for p in getattr(getattr(ev, "content", None), "parts", []) or []:
                if getattr(p, "function_call", None):
                    tool_calls.append(p.function_call.name)
                if getattr(p, "text", None):
                    final_text += p.text
        return tool_calls, final_text

    calls, text = asyncio.run(_run())
    assert calls == ["lookup_lag"]
    assert "120" in text
    assert turn_counter["n"] == 2
