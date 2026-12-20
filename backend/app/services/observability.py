"""Lightweight structured JSON logging and low-cardinality Prometheus metrics."""

import json
import logging
import os
import threading
from collections import defaultdict
from typing import Any

from backend.app.database import utc_now

_obs_logger = logging.getLogger("recon.observability")

_FORBIDDEN_LABEL_KEYS = frozenset(
    {
        "customer_id",
        "transaction_id",
        "incident_id",
        "user_id",
        "email",
        "correlation_id",
        "merchant_reference",
        "ip",
        "ip_address",
    }
)


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        from backend.app.services.llm_providers import redact_secrets
        from backend.app.services.rag.pii_redactor import redact_pii

        return redact_pii(redact_secrets(val))
    if isinstance(val, dict):
        return {k: _sanitize_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_value(v) for v in val]
    return val


def log_operational_event(
    *,
    service: str,
    event: str,
    severity: str = "INFO",
    correlation_id: str | None = None,
    incident_id: str | None = None,
    worker_id: str | None = None,
    duration_ms: float | None = None,
    outcome: str = "ok",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a single-line structured JSON operational log with PII/secret redaction."""
    record: dict[str, Any] = {
        "timestamp": utc_now().isoformat(),
        "severity": severity.upper(),
        "service": service,
        "event": event,
        "correlation_id": correlation_id,
        "incident_id": incident_id,
        "worker_id": worker_id,
        "pid": os.getpid(),
        "duration_ms": round(float(duration_ms), 3) if duration_ms is not None else None,
        "outcome": outcome,
    }
    if details:
        record["details"] = _sanitize_value(details)
    line = json.dumps(record, default=str)
    level = getattr(logging, severity.upper(), logging.INFO)
    _obs_logger.log(level, line)
    return record


def _normalize_labels(labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not labels:
        return ()
    cleaned: list[tuple[str, str]] = []
    for k, v in sorted(labels.items()):
        lk = str(k).strip().lower()
        if lk in _FORBIDDEN_LABEL_KEYS:
            raise ValueError(f"High-cardinality or PII metric label '{k}' is forbidden.")
        cleaned.append((lk, str(v)[:64]))
    return tuple(cleaned)


class MetricsRegistry:
    """Thread-safe, low-cardinality operational metrics with Prometheus text exposition."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(dict)
        self._gauges: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(dict)
        self._latencies: dict[str, dict[tuple[tuple[str, str], ...], dict[str, float]]] = defaultdict(dict)

    def inc(self, name: str, amount: float = 1.0, labels: dict[str, str] | None = None) -> None:
        key = _normalize_labels(labels)
        with self._lock:
            self._counters[name][key] = self._counters[name].get(key, 0.0) + float(amount)

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        key = _normalize_labels(labels)
        with self._lock:
            self._gauges[name][key] = float(value)

    def observe_latency(self, name: str, ms: float, labels: dict[str, str] | None = None) -> None:
        key = _normalize_labels(labels)
        with self._lock:
            bucket = self._latencies[name].setdefault(key, {"count": 0.0, "sum_ms": 0.0, "last_ms": 0.0})
            bucket["count"] += 1.0
            bucket["sum_ms"] += float(ms)
            bucket["last_ms"] = float(ms)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": {k: {str(dict(lk)): v for lk, v in d.items()} for k, d in self._counters.items()},
                "gauges": {k: {str(dict(lk)): v for lk, v in d.items()} for k, d in self._gauges.items()},
                "latencies": {k: {str(dict(lk)): dict(v) for lk, v in d.items()} for k, d in self._latencies.items()},
            }

    @staticmethod
    def _fmt_labels(key: tuple[tuple[str, str], ...]) -> str:
        if not key:
            return ""
        parts = [f'{k}="{v.replace(chr(34), chr(92) + chr(34))}"' for k, v in key]
        return "{" + ",".join(parts) + "}"

    def render_prometheus(self, extra_gauges: dict[str, float] | None = None) -> str:
        lines: list[str] = []
        with self._lock:
            for name, series in sorted(self._counters.items()):
                lines.append(f"# TYPE {name} counter")
                for key, val in sorted(series.items()):
                    lines.append(f"{name}{self._fmt_labels(key)} {val}")
            for name, series in sorted(self._gauges.items()):
                lines.append(f"# TYPE {name} gauge")
                for key, val in sorted(series.items()):
                    lines.append(f"{name}{self._fmt_labels(key)} {val}")
            for name, series in sorted(self._latencies.items()):
                lines.append(f"# TYPE {name}_count counter")
                for key, val in sorted(series.items()):
                    lines.append(f"{name}_count{self._fmt_labels(key)} {val['count']}")
                lines.append(f"# TYPE {name}_sum counter")
                for key, val in sorted(series.items()):
                    lines.append(f"{name}_sum{self._fmt_labels(key)} {round(val['sum_ms'], 3)}")
        if extra_gauges:
            for name, val in sorted(extra_gauges.items()):
                lines.append(f"# TYPE {name} gauge")
                lines.append(f"{name} {val}")
        return "\n".join(lines) + ("\n" if lines else "")


metrics = MetricsRegistry()
