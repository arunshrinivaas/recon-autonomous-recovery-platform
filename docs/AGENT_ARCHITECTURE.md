# Agent Architecture

RECON's investigation and diagnosis layer is implemented under `backend/app/agents/` using **Google ADK** (`orchestrator.py`, `adk_llm_adapter.py`, `tools.py`) paired with **Model Context Protocol (MCP)** servers (`backend/app/mcp/ops_server.py`, `rag_server.py`).

## Agent Investigation Workflow

```mermaid
flowchart TD
    Trigger["Incident Created (DETECTED)"] --> Gather["Gather Transaction & Event Timeline"]
    Gather --> Mode{"RECON_LLM_ROUTING_ENABLED?"}
    Mode -->|"true (API Key Configured)"| LLM["Multi-Provider ADK / Gemini / OpenRouter"]
    Mode -->|"false (Default Podman / Offline)"| Fallback["Deterministic Rule & Causal RCA Engine"]
    LLM --> Tools["MCP Ops & RAG Tool Calls"]
    Fallback --> Tools
    Tools --> Diagnosis["Structured Root Cause + Confidence Score"]
    Diagnosis --> Plan["Bounded Recovery Plan Proposal"]
    Plan --> Gate["Human Operator Approval Gate"]
```

## Key Components

1. **`orchestrator.py`**: Coordinates the `DETECT -> INVESTIGATE -> CORRELATE -> DIAGNOSE -> PLAN` stages and records structured investigation artifacts.
2. **`adk_llm_adapter.py`**: Routes LLM calls when `RECON_LLM_ROUTING_ENABLED=true` and seamlessly falls back to deterministic causal rules when `RECON_LLM_ROUTING_ENABLED=false` or when external provider keys are absent.
3. **`mcp/ops_server.py` & `mcp/rag_server.py`**: Expose read-only operational diagnostics, AUREN order snapshot lookups, and runbook/historical incident retrieval without granting arbitrary write access.
