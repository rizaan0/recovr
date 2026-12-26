"""Live Phase 6 workflow. Scenario labels are not used by the incident engine."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "reference-app"
FAILGUARD = ROOT / "failguard"
QUERY = "http://127.0.0.1:8090"

pytestmark = pytest.mark.docker


def _wait(predicate, timeout: float, message: str):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.4)
    raise AssertionError(f"{message}: {last}")


def _ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _traffic(seconds: float, timeout: float = 6.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            httpx.get("http://127.0.0.1:18080/work", timeout=timeout)
        except httpx.HTTPError:
            pass
        time.sleep(0.25)


@pytest.fixture(scope="module")
def incident_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["FAILGUARD_STALE_AFTER"] = "20"
    subprocess.run(["docker", "compose", "up", "-d"], cwd=FAILGUARD, check=True, capture_output=True, text=True)
    server = subprocess.Popen([sys.executable, "-m", "failguard", "serve"], cwd=ROOT, env=env)
    ref_env = os.environ.copy()
    ref_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(["docker", "compose", "up", "-d", "--build"], cwd=REFERENCE, env=ref_env, check=True, capture_output=True, text=True)
    try:
        _wait(lambda: _ok("http://127.0.0.1:13133/"), 40, "collector did not become healthy")
        _wait(lambda: _ok(f"{QUERY}/v1/self"), 20, "query API did not start")
        _wait(lambda: _ok("http://127.0.0.1:18080/live"), 60, "gateway did not start")
        deadline = time.time() + 70
        while time.time() < deadline:
            _traffic(2)
            coverage = httpx.get(f"{QUERY}/v1/coverage", timeout=3).json().get("coverage", {})
            if coverage.get("beta", {}).get("status") in {"healthy", "anomalous"}:
                break
        else:
            raise AssertionError("detector did not finish warmup")
        yield
    finally:
        httpx.delete("http://127.0.0.1:19092/faults", timeout=3)
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_dashboard_serves_live_backend_shell(incident_stack):
    page = httpx.get(f"{QUERY}/", timeout=3)
    assert page.status_code == 200
    assert "FailGuard" in page.text
    assert httpx.get(f"{QUERY}/dashboard/app.js", timeout=3).status_code == 200


def test_fault_creates_incident_diagnosis_ack_and_recovery(incident_stack):
    httpx.post("http://127.0.0.1:19092/faults", json={"delay_ms": 800}, timeout=3)
    try:
        _traffic(40)
        incident = _wait(_open_incident, 20, "incident was not created")
        assert incident["diagnosis"] is not None
        assert incident["diagnosis"]["status"] in {"diagnosed", "inconclusive"}
        if incident["diagnosis"]["status"] == "diagnosed":
            assert incident["diagnosis"]["causes"]
        acknowledged = httpx.post(f"{QUERY}/v1/incidents/{incident['id']}/acknowledge", timeout=3).json()
        assert acknowledged["status"] == "acknowledged"
        assert acknowledged["acknowledged_at"]
    finally:
        httpx.delete("http://127.0.0.1:19092/faults", timeout=3)
    _traffic(20)
    resolved = _wait(lambda: _resolved_incident(incident["id"]), 40, "incident did not resolve from monitoring")
    assert resolved["status"] == "resolved"
    assert resolved["resolved_at"]


def _open_incident():
    incidents = httpx.get(f"{QUERY}/v1/incidents", timeout=3).json()["incidents"]
    for item in incidents:
        if item["status"] in {"open", "acknowledged", "reopened"} and item.get("diagnosis"):
            return item
    return None


def _resolved_incident(incident_id: int):
    item = httpx.get(f"{QUERY}/v1/incidents/{incident_id}", timeout=3).json()
    return item if item.get("status") == "resolved" else None
