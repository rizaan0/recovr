"""Live Phase 7 recovery demonstrations. Scenario labels are not used by recovery."""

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
EXECUTOR = "http://127.0.0.1:8091"
TOKEN = "phase7-live-token"
CONFIG = FAILGUARD / "tests" / "recovery-live.yaml"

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


def _crash_beta() -> None:
    try:
        httpx.post("http://127.0.0.1:19092/faults", json={"crash": True}, timeout=3)
    except httpx.HTTPError:
        pass
    _wait(lambda: not _ok("http://127.0.0.1:18082/live"), 15, "beta did not crash")


def _start_beta() -> None:
    env = os.environ.copy()
    env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(["docker", "compose", "start", "beta"], cwd=REFERENCE, env=env, check=True, capture_output=True, text=True)
    _wait(lambda: _ok("http://127.0.0.1:18082/live"), 40, "beta did not return")


def _pending_beta():
    recovery = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()
    for action in recovery["actions"]:
        if action["service"] == "beta" and action["status"] == "pending":
            return action
    return None


@pytest.fixture(scope="module")
def recovery_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["FAILGUARD_STALE_AFTER"] = "20"
    env["FAILGUARD_EXECUTOR_TOKEN"] = TOKEN
    env["FAILGUARD_RECOVERY_CONFIG"] = str(CONFIG)
    subprocess.run(["docker", "compose", "up", "-d"], cwd=FAILGUARD, check=True, capture_output=True, text=True)
    executor = subprocess.Popen([sys.executable, "-m", "failguard", "executor"], cwd=ROOT, env=env)
    server = subprocess.Popen([sys.executable, "-m", "failguard", "serve"], cwd=ROOT, env=env)
    ref_env = os.environ.copy()
    ref_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(["docker", "compose", "up", "-d", "--build"], cwd=REFERENCE, env=ref_env, check=True, capture_output=True, text=True)
    try:
        _wait(lambda: _ok("http://127.0.0.1:13133/"), 40, "collector did not become healthy")
        _wait(lambda: _ok(f"{QUERY}/v1/self"), 20, "query API did not start")
        _wait(lambda: _ok(f"{EXECUTOR}/v1/self"), 20, "executor did not start")
        _wait(lambda: _ok("http://127.0.0.1:18080/live"), 60, "gateway did not start")
        deadline = time.time() + 70
        while time.time() < deadline:
            _traffic(2)
            coverage = httpx.get(f"{QUERY}/v1/coverage", timeout=3).json().get("coverage", {})
            if coverage.get("beta", {}).get("status") in {"healthy", "anomalous"}:
                break
        else:
            raise AssertionError("detector did not finish warmup")
        yield {"executor": executor, "env": env}
    finally:
        executor.terminate()
        server.terminate()
        for process in (executor, server):
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_dashboard_exposes_recovery_without_docker_controls(recovery_stack):
    page = httpx.get(f"{QUERY}/", timeout=3)
    script = httpx.get(f"{QUERY}/dashboard/app.js", timeout=3)
    assert page.status_code == 200
    assert "Recovery" in page.text
    assert "/v1/recovery" in script.text
    assert "/v1/restart" not in script.text
    assert "8091" not in script.text
    recovery = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()
    assert recovery["mode"] == "recommend"
    assert recovery["allowlist"] == ["beta"]


def test_successful_approved_restart_is_audited(recovery_stack):
    _crash_beta()
    _traffic(25)
    action = _wait(_pending_beta, 30, "restart recommendation was not created")
    approved = httpx.post(f"{QUERY}/v1/recovery/actions/{action['id']}/approve", timeout=30).json()
    assert approved["status"] == "succeeded"
    assert approved["verified"] is True
    _wait(lambda: _ok("http://127.0.0.1:18082/live"), 20, "beta health was not restored")
    _wait(lambda: _ok("http://127.0.0.1:18082/ready"), 10, "beta readiness was not restored")
    recovery = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()
    events = [item["event"] for item in recovery["audit"] if item["action_id"] == action["id"]]
    assert "recommended" in events
    assert "approved" in events
    assert "executing" in events
    assert "succeeded" in events
    incident = httpx.get(f"{QUERY}/v1/incidents/{action['incident_id']}", timeout=3).json()
    assert incident["id"] == action["incident_id"]


def test_unauthorized_and_database_restarts_are_rejected(recovery_stack):
    gateway = httpx.post(f"{QUERY}/v1/recovery/request", json={"service": "gateway", "action": "restart"}, timeout=5).json()
    database = httpx.post(f"{QUERY}/v1/recovery/request", json={"service": "postgres", "action": "restart"}, timeout=5).json()
    assert gateway["status"] == "blocked"
    assert database["status"] == "blocked"
    denied = httpx.post(
        f"{EXECUTOR}/v1/restart",
        json={"service": "gateway", "action": "restart"},
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=5,
    )
    db_denied = httpx.post(
        f"{EXECUTOR}/v1/restart",
        json={"service": "postgres", "action": "restart"},
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=5,
    )
    smuggled = httpx.post(
        f"{EXECUTOR}/v1/restart",
        json={"service": "beta", "action": "restart", "command": "docker ps"},
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=5,
    )
    assert denied.status_code == 403
    assert db_denied.status_code == 403
    assert smuggled.status_code == 422
    recovery = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()
    reasons = [item["reason"] for item in recovery["audit"] if item["event"] == "blocked"]
    assert any("not allowlisted" in reason for reason in reasons)
    assert any("stateful" in reason for reason in reasons)


def test_failed_recovery_retry_and_cooldown(recovery_stack):
    recovery = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()
    succeeded = [item for item in recovery["actions"] if item["service"] == "beta" and item["status"] == "succeeded"]
    assert succeeded
    _crash_beta()
    _traffic(25)
    cooled_action = _wait(_pending_beta, 30, "recommendation during cooldown was not created")
    cooled = httpx.post(f"{QUERY}/v1/recovery/actions/{cooled_action['id']}/approve", timeout=10).json()
    assert cooled["status"] == "blocked"
    assert "cooldown" in cooled["reason"]

    time.sleep(61)
    recovery_stack["executor"].terminate()
    recovery_stack["executor"].wait(timeout=10)
    action = _wait(_pending_beta, 30, "recommendation after cooldown was not created")
    failed = httpx.post(f"{QUERY}/v1/recovery/actions/{action['id']}/approve", timeout=15).json()
    assert failed["status"] == "failed"
    assert "unavailable" in failed["reason"]
    assert not _ok("http://127.0.0.1:18082/live")
    incident = httpx.get(f"{QUERY}/v1/incidents/{action['incident_id']}", timeout=3).json()
    assert incident["status"] != "resolved"
    retry = httpx.post(f"{QUERY}/v1/recovery/request", json={"service": "beta", "action": "restart"}, timeout=5).json()
    assert retry["status"] == "blocked"
    assert "retry budget exhausted" in retry["reason"]
    audit = httpx.get(f"{QUERY}/v1/recovery", timeout=3).json()["audit"]
    events = [item["event"] for item in audit]
    assert "failed" in events
    assert "blocked" in events
    _start_beta()
