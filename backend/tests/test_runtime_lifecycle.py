"""Milestone 4.7.1 tests: runtime lifecycle, startup failure rollback, and multi-process worker isolation."""

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services.kafka_consumer import kafka_consumer_manager
from backend.app.services.kafka_publisher import kafka_publisher
from backend.app.services.monitoring_worker import monitor_worker
from backend.app.services.worker_lifecycle import BackgroundServiceManager, background_manager


def test_normal_and_repeated_lifespan_startup_shutdown(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'life_norm.db'}"
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "database_mode", "sqlite")
    monkeypatch.setattr(settings, "event_bus_mode", "simulated")
    monkeypatch.setattr(settings, "runtime_role", "all")
    monkeypatch.setattr(settings, "seed_demo_on_startup", False)

    for _ in range(2):
        with TestClient(app) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            assert background_manager.active_owner is True
            assert monitor_worker.status == "RUNNING"
        assert background_manager.active_owner is False
        assert monitor_worker.status == "STOPPED"


def test_runtime_role_api_never_starts_background_workers(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'life_api.db'}"
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "database_mode", "sqlite")
    monkeypatch.setattr(settings, "event_bus_mode", "simulated")
    monkeypatch.setattr(settings, "runtime_role", "api")
    monkeypatch.setattr(settings, "seed_demo_on_startup", False)

    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert background_manager.active_owner is False
        assert monitor_worker.status == "STOPPED"


def test_kafka_startup_failure_rolls_back_publisher_and_releases_lock(tmp_path, monkeypatch):
    db_url = f"sqlite:///{tmp_path / 'life_fail.db'}"
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "database_mode", "sqlite")
    monkeypatch.setattr(settings, "event_bus_mode", "kafka")
    monkeypatch.setattr(settings, "runtime_role", "all")

    events: list[str] = []

    async def _ok_topics(**kwargs):
        events.append("topics")

    async def _ok_pub_start():
        events.append("pub_start")

    async def _ok_pub_stop():
        events.append("pub_stop")

    async def _fail_cons_start():
        events.append("cons_start_fail")
        raise RuntimeError("Simulated consumer start failure")

    monkeypatch.setattr("backend.app.services.worker_lifecycle.ensure_recon_topics", _ok_topics)
    monkeypatch.setattr(kafka_publisher, "start", _ok_pub_start)
    monkeypatch.setattr(kafka_publisher, "stop", _ok_pub_stop)
    monkeypatch.setattr(kafka_consumer_manager, "start_all", _fail_cons_start)

    mgr = BackgroundServiceManager()
    with pytest.raises(RuntimeError, match="Simulated consumer start failure"):
        asyncio.run(mgr.start())

    assert events == ["topics", "pub_start", "cons_start_fail", "pub_stop"]
    assert mgr.active_owner is False
    assert mgr._lock is None


def test_two_worker_multiprocess_prevents_duplicate_background_loops(tmp_path):
    """Spawn two real OS processes sharing the same DB URL; only one may own background loops."""
    db_url = f"sqlite:///{tmp_path / 'life_2proc.db'}"
    script_hold = (
        "import asyncio, json, sys\n"
        "from backend.app.config import settings\n"
        "from backend.app.services.worker_lifecycle import BackgroundServiceManager\n"
        "settings.database_url = sys.argv[1]\n"
        "settings.event_bus_mode = 'simulated'\n"
        "settings.runtime_role = 'all'\n"
        "async def run():\n"
        "    mgr = BackgroundServiceManager()\n"
        "    owned = await mgr.start()\n"
        "    print(json.dumps({'owned': owned}), flush=True)\n"
        "    if sys.argv[2] == 'wait_stdin':\n"
        "        await asyncio.to_thread(sys.stdin.readline)\n"
        "    await mgr.stop()\n"
        "asyncio.run(run())\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.getcwd()

    p1 = subprocess.Popen(
        [sys.executable, "-c", script_hold, db_url, "wait_stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    line1 = p1.stdout.readline().strip()
    assert line1, f"p1 failed: {p1.stderr.read()}"
    r1 = json.loads(line1)

    p2 = subprocess.run(
        [sys.executable, "-c", script_hold, db_url, "nowait"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert p2.returncode == 0, p2.stderr
    r2 = json.loads(p2.stdout.strip())

    # Release p1 cleanly
    p1.stdin.write("done\n")
    p1.stdin.flush()
    p1.wait(timeout=10)
    assert p1.returncode == 0
    assert r1["owned"] is True
    assert r2["owned"] is False

    # After p1 exits, a third process can acquire ownership cleanly
    p3 = subprocess.run(
        [sys.executable, "-c", script_hold, db_url, "nowait"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert p3.returncode == 0, p3.stderr
    r3 = json.loads(p3.stdout.strip())
    assert r3["owned"] is True
