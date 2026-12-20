"""Milestone 4.1 Tests: Read-Only MCP Servers (recon-ops-mcp & recon-rag-mcp) & ADK MCPToolset."""

import asyncio
import json
import sys
import uuid
from decimal import Decimal

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.agents.orchestrator import orchestrator
from backend.app.config import Settings, settings
from backend.app.database import utc_now
from backend.app.mcp.client import (
    OPS_SERVER_MODULE,
    RAG_SERVER_MODULE,
    _server_env,
    build_adk_mcp_toolsets,
    call_mcp_tool_sync,
)
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, DeploymentRecord, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.services.model_gateway import ModelResponse, model_gateway
from backend.app.services.rag import RagIngestionService


def _list_tools_sync(module_name: str, db_mode: str, db_url: str) -> list[str]:
    async def _run():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", module_name],
            env=_server_env(db_mode=db_mode, db_url=db_url),
        )
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as sess:
                await asyncio.wait_for(sess.initialize(), timeout=5.0)
                tools = await asyncio.wait_for(sess.list_tools(), timeout=5.0)
                return sorted(t.name for t in tools.tools)

    return asyncio.run(_run())


def test_mcp_config_validation_and_adk_toolset_registration(monkeypatch):
    with pytest.raises(ValueError):
        Settings(mcp_mode="http_unsupported")

    monkeypatch.setattr(settings, "mcp_mode", "disabled")
    assert build_adk_mcp_toolsets() == []

    monkeypatch.setattr(settings, "mcp_mode", "stdio")
    toolsets = build_adk_mcp_toolsets()
    assert len(toolsets) == 2


def test_mcp_servers_tool_discovery_and_security_boundaries(db_session: Session):
    if db_session.bind is None or db_session.bind.dialect.name != "postgresql":
        # Subprocess STDIO servers require a file/PG DB rather than in-memory sqlite://
        return

    db_url = db_session.bind.url.render_as_string(hide_password=False)
    ops_tools = _list_tools_sync(OPS_SERVER_MODULE, "postgresql", db_url)
    rag_tools = _list_tools_sync(RAG_SERVER_MODULE, "postgresql", db_url)

    assert ops_tools == sorted(
        [
            "inspect_incident",
            "search_application_logs",
            "inspect_database_consistency",
            "inspect_kafka_health",
            "inspect_consumer_lag",
            "inspect_recent_deployments",
        ]
    )
    assert rag_tools == sorted(
        [
            "retrieve_operational_knowledge",
            "get_runbook_reference",
            "get_historical_incident_reference",
        ]
    )

    # Verify zero mutating/forbidden tools are exposed
    all_names = set(ops_tools + rag_tools)
    forbidden_substrings = ("execute", "approve", "reject", "replay", "sql", "shell", "write", "delete")
    for name in all_names:
        assert not any(f in name.lower() for f in forbidden_substrings)


def test_real_mcp_stdio_invocation_and_adk_orchestrator_integration(
    db_session: Session, monkeypatch
):
    if db_session.bind is None or db_session.bind.dialect.name != "postgresql":
        return

    db_url = db_session.bind.url.render_as_string(hide_password=False)
    run_id = uuid.uuid4().hex[:6]

    # Seed verified historical incident + runbook + current incident telemetry
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    ing = RagIngestionService(db_session, gateway=model_gateway)
    ing.ingest_runbook(
        source_id=f"rb_mcp_{run_id}",
        title="MCP Missing Order Runbook",
        markdown_text="# MCP Missing Order Runbook\n\n## Steps\nVerify MISSING_ORDER before RECONSTRUCT_ORDER.\n",
        service_tags=["orders"],
    )

    hist_txn = Transaction(
        id=f"txn_mh_{run_id}",
        provider_transaction_id=f"pay_mh_{run_id}",
        merchant_reference=f"ORD-MH-{run_id}",
        amount=Decimal("1000.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    cur_txn = Transaction(
        id=f"txn_mc_{run_id}",
        provider_transaction_id=f"pay_mc_{run_id}",
        merchant_reference=f"ORD-MC-{run_id}",
        correlation_id=f"corr_mc_{run_id}",
        amount=Decimal("2500.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        is_synthetic=False,
        data_origin="AUREN",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add_all([hist_txn, cur_txn])
    db_session.flush()

    hist_inc = Incident(
        id=f"inc_mh_{run_id}",
        transaction_id=hist_txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="RESOLVED",
        description="Resolved MISSING_ORDER",
        evidence_json="{}",
        rca_json=json.dumps({"primary_hypothesis": "Order write dropped."}),
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    hist_rec = Recovery(
        id=f"rec_mh_{run_id}",
        incident_id=hist_inc.id,
        idempotency_key=f"idem_mh_{run_id}",
        proposed_action="Reconstruct order",
        operation_type="RECONSTRUCT_ORDER",
        target="auren_commerce_api",
        approval_status="APPROVED",
        execution_status="COMPLETED",
        verification_status="VERIFIED",
        execution_result="RECONSTRUCTED",
    )
    cur_inc = Incident(
        id=f"inc_mc_{run_id}",
        transaction_id=cur_txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="OPEN",
        description="Payment succeeded but MISSING_ORDER detected",
        evidence_json="{}",
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add_all([hist_inc, hist_rec, cur_inc])
    db_session.flush()

    db_session.add_all(
        [
            ApplicationLog(
                id=f"log_mc_{run_id}",
                service_name="orders-service",
                level="ERROR",
                message="Order insert failed",
                correlation_id=cur_txn.correlation_id,
                transaction_id=cur_txn.id,
                incident_id=cur_inc.id,
                timestamp=utc_now(),
            ),
            KafkaEvent(
                id=f"kfk_mc_{run_id}",
                topic="recon.orders.events",
                consumer_group="recon-incident-investigation",
                event_id=f"evt_mc_{run_id}",
                correlation_id=cur_txn.merchant_reference,
                transaction_id=cur_txn.id,
                status="FAILED",
                lag_count=5,
                timestamp=utc_now(),
            ),
            DeploymentRecord(
                id=f"dep_mc_{run_id}",
                service_name="orders-service",
                version="v1.2.3",
                commit_sha="abc1234",
                status="DEPLOYED",
                notes="routine",
                deployed_at=utc_now(),
            ),
        ]
    )
    db_session.commit()
    ing.ingest_verified_incident(hist_inc.id)

    # 1. Direct STDIO calls to recon-ops-mcp & recon-rag-mcp
    inc_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_incident",
        {"incident_id": cur_inc.id, "correlation_id": cur_txn.correlation_id},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert inc_res["ok"] is True
    assert inc_res["incident"]["id"] == cur_inc.id

    logs_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "search_application_logs",
        {"transaction_id": cur_txn.id, "correlation_id": cur_txn.correlation_id},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert logs_res["ok"] is True
    assert logs_res["count"] >= 1

    db_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_database_consistency",
        {"transaction_id": cur_txn.id},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert db_res["ok"] is True
    assert db_res["transaction"]["id"] == cur_txn.id

    kfk_health = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_kafka_health",
        {},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert kfk_health["ok"] is True
    assert kfk_health["kafka_lag_total"] >= 5

    kfk_lag = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_consumer_lag",
        {"transaction_id": cur_txn.id, "merchant_reference": cur_txn.merchant_reference},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert kfk_lag["ok"] is True
    assert len(kfk_lag["correlated_events"]) >= 1

    dep_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_recent_deployments",
        {"limit": 5},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert dep_res["ok"] is True
    assert dep_res["count"] >= 1

    rb_res = call_mcp_tool_sync(
        RAG_SERVER_MODULE,
        "get_runbook_reference",
        {"source_id": f"rb_mcp_{run_id}"},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert rb_res["ok"] is True
    assert rb_res["untrusted_reference_data"] is True

    hist_res = call_mcp_tool_sync(
        RAG_SERVER_MODULE,
        "get_historical_incident_reference",
        {"incident_id": hist_inc.id},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert hist_res["ok"] is True
    assert hist_res["incident_id"] == hist_inc.id

    # Invalid input returns structured error cleanly
    bad_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_incident",
        {"incident_id": ""},
        db_mode="postgresql",
        db_url=db_url,
    )
    assert bad_res["ok"] is False

    # 2. ADK Orchestrator with RECON_MCP_MODE=stdio (no duplicate in-process call!)
    monkeypatch.setattr(settings, "mcp_mode", "stdio")
    monkeypatch.setattr(
        model_gateway,
        "generate_structured",
        lambda *a, **kw: ModelResponse(available=False, provider=None, model=None, output=None, error="disabled"),
    )
    in_proc_calls = []
    monkeypatch.setattr(
        "backend.app.agents.orchestrator.retrieve_operational_knowledge",
        lambda *a, **kw: (in_proc_calls.append(1) or {"retrieval_mode": "UNAVAILABLE", "results": []}),
    )

    rca = orchestrator.investigate(db_session, cur_inc)
    assert len(in_proc_calls) == 0  # No duplicate execution when MCP succeeded
    assert len(rca["knowledge_citations"]) >= 1
    ev = json.loads(cur_inc.evidence_json)
    assert ev["mcp_telemetry"]["mcp_mode"] == "stdio"
    assert ev["mcp_telemetry"]["mcp_used"] is True
    assert ev["mcp_telemetry"]["fallback_used"] is False

    # Recovery remains strictly PENDING / NOT_STARTED
    rec = db_session.scalar(select(Recovery).where(Recovery.incident_id == cur_inc.id))
    assert rec is not None
    assert rec.approval_status == "PENDING"
    assert rec.execution_status == "NOT_STARTED"


def test_mcp_timeout_and_unavailable_fallback(db_session: Session, monkeypatch):
    # Timeout returns structured error cleanly
    timeout_res = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_kafka_health",
        {},
        timeout_seconds=0.0001,
    )
    assert timeout_res["ok"] is False
    assert "timed out" in timeout_res["error"].lower() or "failed" in timeout_res["error"].lower()

    # Orchestrator falls back cleanly when MCP fails or returns malformed payload
    run_id = uuid.uuid4().hex[:6]
    txn = Transaction(
        id=f"txn_mf_{run_id}",
        provider_transaction_id=f"pay_mf_{run_id}",
        merchant_reference=f"ORD-MF-{run_id}",
        amount=Decimal("900.00"),
        currency="INR",
        payment_status="SUCCEEDED",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(txn)
    db_session.flush()
    inc = Incident(
        id=f"inc_mf_{run_id}",
        transaction_id=txn.id,
        incident_type="MISSING_ORDER",
        severity="HIGH",
        status="OPEN",
        description="Fallback test",
        evidence_json="{}",
        detected_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(inc)
    db_session.commit()

    monkeypatch.setattr(settings, "mcp_mode", "stdio")
    monkeypatch.setattr(
        "backend.app.agents.orchestrator.call_mcp_tool_sync",
        lambda *a, **kw: {"ok": False, "error": "simulated MCP crash"},
    )
    monkeypatch.setattr(
        model_gateway,
        "generate_structured",
        lambda *a, **kw: ModelResponse(available=False, provider=None, model=None, output=None, error="disabled"),
    )

    rca = orchestrator.investigate(db_session, inc)
    ev = json.loads(inc.evidence_json)
    assert ev["mcp_telemetry"]["mcp_mode"] == "stdio"
    assert ev["mcp_telemetry"]["mcp_used"] is False
    assert ev["mcp_telemetry"]["fallback_used"] is True
    assert "simulated MCP crash" in ev["mcp_telemetry"]["fallback_reason"]
    assert rca["analysis_mode"] == "DETERMINISTIC_FALLBACK"


def test_mcp_error_sanitization_never_leaks_sql_or_credentials(tmp_path, caplog):
    from sqlalchemy.exc import ProgrammingError
    from backend.app.mcp.common import structured_error

    # 1. Simulated SQLAlchemy ProgrammingError with SQL, sensitive params, and DB URL
    sa_err = ProgrammingError(
        statement="SELECT * FROM operators WHERE password_hash = %(secret)s",
        params={"secret": "TopSecretToken999"},
        orig=Exception("postgresql+psycopg://admin:TopSecret123@db.internal:5432/recon relation missing"),
    )
    res = structured_error("inspect_incident", sa_err, correlation_id="corr_san_1")
    serialized = json.dumps(res)
    assert res["ok"] is False
    assert res["error_code"] == "DATABASE_ERROR"
    assert res["category"] == "ProgrammingError"
    assert res["correlation_id"] == "corr_san_1"
    for forbidden in ("SELECT", "password_hash", "TopSecretToken999", "TopSecret123", "db.internal", "[SQL:", "[parameters:"):
        assert forbidden not in serialized

    # Server-side log recorded sanitized diagnostic (DB URL redacted)
    assert any("mcp.tool_error" in rec.message and "[REDACTED_DB_URL]" in rec.message for rec in caplog.records)

    # 2. Live STDIO call against an uninitialized SQLite DB never leaks SQL
    empty_db = tmp_path / "empty_uninit.db"
    live_err = call_mcp_tool_sync(
        OPS_SERVER_MODULE,
        "inspect_kafka_health",
        {"correlation_id": "corr_live_san"},
        db_mode="sqlite",
        db_url=f"sqlite:///{empty_db}",
    )
    assert live_err["ok"] is False
    assert live_err["error_code"] == "DATABASE_ERROR"
    assert live_err["correlation_id"] == "corr_live_san"
    assert "SELECT" not in live_err["error"]
    assert "kafka_events" not in live_err["error"]


def test_mcp_startup_mode_validation_and_dedup(monkeypatch):
    from backend.app.agents.orchestrator import _build_planner_tools

    monkeypatch.setattr(settings, "mcp_mode", "invalid_mode")
    with pytest.raises(ValueError):
        build_adk_mcp_toolsets()

    monkeypatch.setattr(settings, "mcp_mode", "disabled")
    assert len(_build_planner_tools()) == 1

    monkeypatch.setattr(settings, "mcp_mode", "stdio")
    tools = _build_planner_tools()
    assert len(tools) == 3
    assert len({id(t) for t in tools}) == 3
