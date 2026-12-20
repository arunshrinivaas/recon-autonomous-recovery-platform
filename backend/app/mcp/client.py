"""ADK MCPToolset builders and bounded STDIO MCP client helper."""

import asyncio
import json
import os
import sys
from pathlib import Path

from google.adk.tools.mcp_tool.mcp_toolset import McpToolset, StdioConnectionParams
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.app.config import settings

REPO_ROOT = str(Path(__file__).resolve().parents[3])

OPS_SERVER_MODULE = "backend.app.mcp.ops_server"
RAG_SERVER_MODULE = "backend.app.mcp.rag_server"


def _server_env(
    *,
    db_mode: str | None = None,
    db_url: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO_ROOT
    env["RECON_DATABASE_MODE"] = db_mode or settings.database_mode
    env["RECON_DATABASE_URL"] = db_url or settings.database_url
    return env


def build_stdio_mcp_toolset(
    module_name: str,
    *,
    tool_filter: list[str] | None = None,
    timeout_seconds: float | None = None,
    db_mode: str | None = None,
    db_url: str | None = None,
) -> McpToolset:
    """Construct an ADK McpToolset targeting a local STDIO MCP server."""
    timeout = float(timeout_seconds or settings.mcp_tool_timeout_seconds)
    return McpToolset(
        connection_params=StdioConnectionParams(
            server_params=StdioServerParameters(
                command=sys.executable,
                args=["-m", module_name],
                env=_server_env(db_mode=db_mode, db_url=db_url),
            ),
            timeout=timeout,
        ),
        tool_filter=tool_filter,
    )


def build_adk_mcp_toolsets(
    *,
    db_mode: str | None = None,
    db_url: str | None = None,
) -> list[McpToolset]:
    """Return deduplicated ADK McpToolsets when RECON_MCP_MODE=stdio, else empty list."""
    mode = (settings.mcp_mode or "disabled").strip().lower()
    if mode not in ("disabled", "stdio"):
        raise ValueError(
            f"Unsupported RECON_MCP_MODE '{settings.mcp_mode}'. Must be 'disabled' or 'stdio'."
        )
    if mode == "disabled":
        return []
    specs = [
        (
            OPS_SERVER_MODULE,
            [
                "inspect_incident",
                "search_application_logs",
                "inspect_database_consistency",
                "inspect_kafka_health",
                "inspect_consumer_lag",
                "inspect_recent_deployments",
            ],
        ),
        (
            RAG_SERVER_MODULE,
            [
                "retrieve_operational_knowledge",
                "get_runbook_reference",
                "get_historical_incident_reference",
            ],
        ),
    ]
    seen_modules: set[str] = set()
    toolsets: list[McpToolset] = []
    for mod, t_filter in specs:
        if mod in seen_modules:
            continue
        seen_modules.add(mod)
        toolsets.append(
            build_stdio_mcp_toolset(
                mod,
                tool_filter=t_filter,
                db_mode=db_mode,
                db_url=db_url,
            )
        )
    return toolsets


async def _call_tool_async(
    module_name: str,
    tool_name: str,
    arguments: dict,
    *,
    timeout_seconds: float,
    db_mode: str | None,
    db_url: str | None,
) -> dict:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", module_name],
        env=_server_env(db_mode=db_mode, db_url=db_url),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await asyncio.wait_for(session.initialize(), timeout=timeout_seconds)
            res = await asyncio.wait_for(
                session.call_tool(tool_name, arguments=arguments),
                timeout=timeout_seconds,
            )
            if getattr(res, "isError", False):
                return {"ok": False, "error": "MCP tool returned error status."}
            if getattr(res, "structuredContent", None) and isinstance(res.structuredContent, dict):
                return res.structuredContent
            for item in getattr(res, "content", []) or []:
                text_val = getattr(item, "text", None)
                if text_val:
                    return json.loads(text_val)
            return {"ok": False, "error": "Empty MCP tool response."}


def call_mcp_tool_sync(
    module_name: str,
    tool_name: str,
    arguments: dict,
    *,
    timeout_seconds: float | None = None,
    db_mode: str | None = None,
    db_url: str | None = None,
) -> dict:
    """Invoke a local STDIO MCP tool with bounded timeout and clean session/process teardown."""
    timeout = float(timeout_seconds or settings.mcp_tool_timeout_seconds)
    try:
        return asyncio.run(
            _call_tool_async(
                module_name,
                tool_name,
                arguments,
                timeout_seconds=timeout,
                db_mode=db_mode,
                db_url=db_url,
            )
        )
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"MCP tool '{tool_name}' timed out after {timeout}s."}
    except Exception as exc:
        return {"ok": False, "error": f"MCP invocation failed ({type(exc).__name__}): {exc}"}
