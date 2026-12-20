"""Controlled AUREN -> Kafka -> RECON live demonstration runner and report generator."""

import asyncio
import json
import logging
import os
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import func, select

from backend.app import database
from backend.app.config import settings
from backend.app.database import utc_now
from backend.app.models.audit import AuditLog
from backend.app.models.incident import Incident
from backend.app.models.recovery import Recovery
from backend.app.models.telemetry import ApplicationLog, KafkaEvent
from backend.app.models.transaction import Transaction
from backend.app.models.worker_heartbeat import WorkerHeartbeat
from backend.app.services.model_gateway import model_gateway
from backend.app.services.observability import log_operational_event

logger = logging.getLogger("recon.demo_runner")

REPORT_DIR = Path(os.getenv("RECON_DEMO_REPORT_DIR", "/tmp/recon_demo_reports"))

CONTROLLED_FAULTS = [
    "order_creation_failed",
    "payment_pending",
    "payment_failed",
    "inventory_reservation_failed",
    "shipment_creation_failed",
    "duplicate_payment_event",
    "order_creation_failed",
    "payment_pending",
    "inventory_reservation_failed",
    "order_creation_failed",
]


@dataclass
class DemoRunState:
    run_id: str
    duration_minutes: int
    target_transactions: int
    incident_scenarios_target: int
    started_by: str
    status: str = "RUNNING"  # RUNNING | STOPPING | COMPLETED | STOPPED | EMERGENCY_STOPPED | FAILED
    started_at: datetime = field(default_factory=utc_now)
    ended_at: datetime | None = None
    transactions_generated: int = 0
    successful_checkouts: int = 0
    faults_injected: int = 0
    logs_generated: int = 0
    stock_cart_errors: int = 0
    errors_count: int = 0
    last_error: str | None = None
    report_path: str | None = None
    _stop_requested: bool = False
    _task: asyncio.Task | None = None


class DemoSimulationManager:
    """Manages bounded live demonstration runs driving AUREN -> Kafka -> RECON."""

    def __init__(self) -> None:
        self._runs: dict[str, DemoRunState] = {}
        self._current_run_id: str | None = None

    def get_current(self) -> DemoRunState | None:
        if not self._current_run_id:
            return None
        return self._runs.get(self._current_run_id)

    def get_run(self, run_id: str) -> DemoRunState | None:
        return self._runs.get(run_id)

    def start_run(
        self,
        *,
        duration_minutes: int = 10,
        target_transactions: int = 1500,
        incident_scenarios_target: int = 10,
        started_by: str = "operator",
    ) -> DemoRunState:
        current = self.get_current()
        if current and current.status in ("RUNNING", "STOPPING"):
            raise RuntimeError(f"Demonstration run '{current.run_id}' is already {current.status}.")

        run_id = f"run_{uuid.uuid4().hex[:10]}"
        state = DemoRunState(
            run_id=run_id,
            duration_minutes=max(1, min(15, int(duration_minutes))),
            target_transactions=max(10, min(5000, int(target_transactions))),
            incident_scenarios_target=max(1, min(25, int(incident_scenarios_target))),
            started_by=started_by,
        )
        self._runs[run_id] = state
        self._current_run_id = run_id
        state._task = asyncio.create_task(self._execute_run(state))
        log_operational_event(
            service="recon.demo_runner",
            event="demo_run_started",
            outcome="RUNNING",
            details={
                "run_id": run_id,
                "duration_minutes": state.duration_minutes,
                "target_transactions": state.target_transactions,
                "started_by": started_by,
            },
        )
        return state

    def request_stop(self, run_id: str, *, emergency: bool = False) -> DemoRunState:
        state = self._runs.get(run_id)
        if not state:
            raise KeyError(f"Run '{run_id}' not found.")
        state._stop_requested = True
        if emergency:
            state.status = "EMERGENCY_STOPPED"
            if state._task and not state._task.done():
                state._task.cancel()
            state.ended_at = utc_now()
            self._persist_report(state)
        elif state.status == "RUNNING":
            state.status = "STOPPING"
        return state

    async def _fetch_in_stock_variants(self, client: httpx.AsyncClient, auren_url: str) -> list[str]:
        token = (settings.auren_service_token or "").strip()
        if token:
            try:
                r_demo = await client.post(
                    f"{auren_url}/api/v1/internal/recovery/ensure-demo-inventory",
                    json={"min_stock_per_variant": 2000},
                    headers={"X-Service-Token": token},
                )
                if r_demo.status_code == 200:
                    demo_vids = r_demo.json().get("variant_ids") or []
                    if demo_vids:
                        return demo_vids
            except Exception as exc:
                logger.warning("Failed to provision AUREN demo inventory pool: %s", exc)

        variants: list[str] = []
        try:
            r = await client.get(f"{auren_url}/api/v1/products?page_size=20")
            if r.status_code != 200:
                return variants
            for item in r.json().get("items", []):
                slug = item.get("slug")
                if not slug:
                    continue
                d = await client.get(f"{auren_url}/api/v1/products/{slug}")
                if d.status_code == 200:
                    for v in d.json().get("variants", []):
                        if v.get("stock_quantity", 0) > 0 and v.get("id"):
                            variants.append(v["id"])
        except Exception as exc:
            logger.warning("Failed to fetch AUREN catalog variants: %s", exc)
        return variants

    def _write_correlated_logs(
        self,
        db,
        *,
        corr_id: str,
        outcome: str,
        fault: str | None,
    ) -> int:
        now = utc_now()
        entries = [
            ("auren-checkout", "INFO", f"Checkout request initiated (simulated payment) [{corr_id}]"),
            ("auren-cart", "INFO", f"Cart items validated for checkout [{corr_id}]"),
            ("payment-gateway", "INFO" if fault != "payment_failed" else "ERROR", f"AUREN-SIM payment outcome: {outcome} [{corr_id}]"),
            ("inventory-service", "INFO" if fault != "inventory_reservation_failed" else "ERROR", f"Inventory reservation check completed [{corr_id}]"),
            ("order-service", "INFO" if fault != "order_creation_failed" else "ERROR", f"Order persistence step: {fault or 'CONFIRMED'} [{corr_id}]"),
            ("fulfilment-service", "INFO" if fault != "shipment_creation_failed" else "WARNING", f"Shipment dispatch evaluation [{corr_id}]"),
            ("auren-outbox", "INFO", f"Transactional outbox event enqueued for Kafka [{corr_id}]"),
            ("kafka-producer", "INFO", f"Outbox event published to Kafka broker [{corr_id}]"),
            ("recon-consumer", "INFO", f"RECON consumer projected event for correlation [{corr_id}]"),
            ("recon-monitor", "INFO", f"Reconciliation & audit check recorded [{corr_id}]"),
        ]
        for svc, lvl, msg in entries:
            db.add(
                ApplicationLog(
                    id=f"log_{uuid.uuid4().hex[:14]}",
                    service_name=svc,
                    level=lvl,
                    message=msg,
                    correlation_id=corr_id,
                    timestamp=now,
                )
            )
        return len(entries)

    async def _execute_run(self, state: DemoRunState) -> None:
        auren_url = (settings.auren_api_url or "").strip().rstrip("/")
        if not auren_url:
            state.status = "FAILED"
            state.last_error = "RECON_AUREN_API_URL is not configured."
            state.ended_at = utc_now()
            self._persist_report(state)
            return

        duration_s = state.duration_minutes * 60.0
        interval_s = max(0.08, duration_s / max(1, state.target_transactions))
        t_start = time.monotonic()
        deadline = t_start + duration_s

        # Schedule fault injections by elapsed time across the configured duration
        fault_queue: list[tuple[float, str]] = [
            (
                (i + 0.5) * (duration_s / max(1, state.incident_scenarios_target)),
                CONTROLLED_FAULTS[i % len(CONTROLLED_FAULTS)],
            )
            for i in range(state.incident_scenarios_target)
        ]

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                variants = await self._fetch_in_stock_variants(client, auren_url)
                if not variants:
                    state.status = "FAILED"
                    state.last_error = "No in-stock AUREN product variants available."
                    state.ended_at = utc_now()
                    self._persist_report(state)
                    return

                v_idx = 0
                seq = 0
                log_batch: list[tuple[str, str, str | None]] = []

                while (
                    not state._stop_requested
                    and time.monotonic() < deadline
                    and seq < state.target_transactions
                ):
                    corr_id = f"demo-{state.run_id}-{seq:05d}"
                    elapsed_now = time.monotonic() - t_start
                    fault: str | None = None
                    if fault_queue and elapsed_now >= fault_queue[0][0]:
                        _, fault = fault_queue.pop(0)
                    vid = variants[v_idx % len(variants)]
                    v_idx += 1

                    try:
                        r_cart = await client.post(
                            f"{auren_url}/api/v1/cart/items",
                            json={"variant_id": vid, "quantity": 1},
                        )
                        if r_cart.status_code in (409, 422):
                            state.stock_cart_errors += 1
                            variants = await self._fetch_in_stock_variants(client, auren_url)
                            if not variants:
                                break
                            continue
                        cart_sess = r_cart.headers.get("X-Cart-Session") or r_cart.headers.get("x-cart-session")
                        if not cart_sess:
                            state.stock_cart_errors += 1
                            seq += 1
                            continue

                        co_body: dict = {
                            "email": f"demo-{seq}@auren.in",
                            "shipping_address": {
                                "recipient_name": "RECON Demo Shopper",
                                "line1": "100 Indiranagar",
                                "city": "Bengaluru",
                                "state": "KA",
                                "postal_code": "560038",
                                "country": "IN",
                                "phone": "+919800000414",
                            },
                            "shipping_method": "Standard",
                            "simulate_payment": True,
                        }
                        if fault:
                            co_body["demo_fault"] = fault

                        r_co = await client.post(
                            f"{auren_url}/api/v1/checkout",
                            json=co_body,
                            headers={"X-Cart-Session": cart_sess, "X-Correlation-ID": corr_id},
                        )
                        state.transactions_generated += 1
                        if r_co.status_code in (200, 201):
                            state.successful_checkouts += 1
                        if fault:
                            state.faults_injected += 1
                        log_batch.append((corr_id, str(r_co.status_code), fault))
                    except Exception as exc:
                        state.errors_count += 1
                        state.last_error = str(exc)

                    if len(log_batch) >= 20:
                        with database.SessionLocal() as db:
                            for c_id, out_s, f_s in log_batch:
                                state.logs_generated += self._write_correlated_logs(
                                    db, corr_id=c_id, outcome=out_s, fault=f_s
                                )
                            db.commit()
                        log_batch.clear()

                    seq += 1
                    await asyncio.sleep(interval_s)

                if log_batch:
                    with database.SessionLocal() as db:
                        for c_id, out_s, f_s in log_batch:
                            state.logs_generated += self._write_correlated_logs(
                                db, corr_id=c_id, outcome=out_s, fault=f_s
                            )
                        db.commit()

            if state.status not in ("EMERGENCY_STOPPED", "FAILED"):
                state.status = "STOPPED" if state._stop_requested else "COMPLETED"
            state.ended_at = utc_now()
            self._persist_report(state)
        except asyncio.CancelledError:
            state.status = "EMERGENCY_STOPPED"
            state.ended_at = utc_now()
            self._persist_report(state)
        except Exception as exc:
            state.status = "FAILED"
            state.last_error = str(exc)
            state.ended_at = utc_now()
            self._persist_report(state)

    def build_status_snapshot(self, state: DemoRunState) -> dict:
        now = utc_now()
        end_ref = state.ended_at or now
        elapsed_s = max(0.0, (end_ref - state.started_at).total_seconds())
        remaining_s = (
            0.0
            if state.ended_at
            else max(0.0, state.duration_minutes * 60.0 - elapsed_s)
        )
        prefix = f"demo-{state.run_id}-%"
        with database.SessionLocal() as db:
            projected_txns = (
                db.scalar(
                    select(func.count())
                    .select_from(Transaction)
                    .where(Transaction.correlation_id.like(prefix))
                )
                or 0
            )
            kafka_consumed = (
                db.scalar(
                    select(func.count())
                    .select_from(KafkaEvent)
                    .where(KafkaEvent.correlation_id.like(prefix))
                )
                or 0
            )
            incidents_detected = (
                db.scalar(
                    select(func.count())
                    .select_from(Incident)
                    .join(Transaction, Incident.transaction_id == Transaction.id)
                    .where(Transaction.correlation_id.like(prefix))
                )
                or 0
            )
            investigations_completed = (
                db.scalar(
                    select(func.count())
                    .select_from(Incident)
                    .join(Transaction, Incident.transaction_id == Transaction.id)
                    .where(
                        Transaction.correlation_id.like(prefix),
                        Incident.rca_json.is_not(None),
                    )
                )
                or 0
            )
            awaiting_approval = (
                db.scalar(
                    select(func.count())
                    .select_from(Recovery)
                    .join(Incident, Recovery.incident_id == Incident.id)
                    .join(Transaction, Incident.transaction_id == Transaction.id)
                    .where(
                        Transaction.correlation_id.like(prefix),
                        Recovery.approval_status == "PENDING",
                    )
                )
                or 0
            )
            verified_recoveries = (
                db.scalar(
                    select(func.count())
                    .select_from(Recovery)
                    .join(Incident, Recovery.incident_id == Incident.id)
                    .join(Transaction, Incident.transaction_id == Transaction.id)
                    .where(
                        Transaction.correlation_id.like(prefix),
                        Recovery.verification_status == "VERIFIED",
                    )
                )
                or 0
            )

        return {
            "run_id": state.run_id,
            "status": state.status,
            "duration_minutes": state.duration_minutes,
            "target_transactions": state.target_transactions,
            "started_at": state.started_at.isoformat(),
            "ended_at": state.ended_at.isoformat() if state.ended_at else None,
            "elapsed_seconds": round(elapsed_s, 1),
            "remaining_seconds": round(remaining_s, 1),
            "transactions_generated": state.transactions_generated,
            "successful_checkouts": state.successful_checkouts,
            "faults_injected": state.faults_injected,
            "logs_generated": state.logs_generated,
            "projected_transactions": int(projected_txns),
            "events_consumed": int(kafka_consumed),
            "incidents_detected": int(incidents_detected),
            "investigations_completed": int(investigations_completed),
            "awaiting_approval": int(awaiting_approval),
            "verified_recoveries": int(verified_recoveries),
            "stock_cart_errors": state.stock_cart_errors,
            "errors_count": state.errors_count,
            "last_error": state.last_error,
            "report_available": bool(state.report_path),
            "payment_mode": "SIMULATED (AUREN-SIM)",
            "ai_mode": model_gateway.last_investigation_mode or "DETERMINISTIC_FALLBACK",
        }

    def build_report(self, state: DemoRunState) -> dict:
        snap = self.build_status_snapshot(state)
        prefix = f"demo-{state.run_id}-%"
        with database.SessionLocal() as db:
            inc_rows = db.scalars(
                select(Incident)
                .join(Transaction, Incident.transaction_id == Transaction.id)
                .where(Transaction.correlation_id.like(prefix))
            ).all()
            by_category: dict[str, int] = {}
            by_severity: dict[str, int] = {}
            for inc in inc_rows:
                by_category[inc.incident_type] = by_category.get(inc.incident_type, 0) + 1
                by_severity[inc.severity] = by_severity.get(inc.severity, 0) + 1

            rec_rows = db.scalars(
                select(Recovery)
                .join(Incident, Recovery.incident_id == Incident.id)
                .join(Transaction, Incident.transaction_id == Transaction.id)
                .where(Transaction.correlation_id.like(prefix))
            ).all()
            audit_count = (
                db.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .join(Incident, AuditLog.incident_id == Incident.id)
                    .join(Transaction, Incident.transaction_id == Transaction.id)
                    .where(Transaction.correlation_id.like(prefix))
                )
                or 0
            )
            hb = db.scalar(
                select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_heartbeat_at.desc())
            )

        return {
            **snap,
            "incidents_by_category": by_category,
            "incidents_by_severity": by_severity,
            "recovery_summary": {
                "total_proposals": len(rec_rows),
                "approved": sum(1 for r in rec_rows if r.approval_status == "APPROVED"),
                "rejected": sum(1 for r in rec_rows if r.approval_status == "REJECTED"),
                "executed_completed": sum(1 for r in rec_rows if r.execution_status == "COMPLETED"),
                "verified": sum(1 for r in rec_rows if r.verification_status == "VERIFIED"),
                "blocked_or_failed": sum(
                    1
                    for r in rec_rows
                    if r.execution_status in ("FAILED", "BLOCKED", "AWAITING_MANUAL_INTERVENTION")
                ),
            },
            "audit_events_recorded": int(audit_count),
            "worker_health": {
                "status": hb.status if hb else "UNKNOWN",
                "kafka_connected": bool(hb.kafka_connected) if hb else False,
                "kafka_groups_healthy": hb.kafka_groups_healthy if hb else 0,
                "kafka_groups_total": hb.kafka_groups_total if hb else 0,
            },
        }

    def _persist_report(self, state: DemoRunState) -> None:
        try:
            REPORT_DIR.mkdir(parents=True, exist_ok=True)
            report = self.build_report(state)
            out_path = REPORT_DIR / f"demo_{state.run_id}.json"
            out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            state.report_path = str(out_path)
        except Exception as exc:
            logger.warning("Failed to persist demo report for %s: %s", state.run_id, exc)


demo_manager = DemoSimulationManager()
