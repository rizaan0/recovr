"""Live Phase 8 CI checks and controlled experiments."""

from __future__ import annotations

import json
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
EXPERIMENT_CONFIG = FAILGUARD / "tests" / "experiments-live.yaml"
REPORT = FAILGUARD / "reports" / "phase8-experiments.json"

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


def _traffic(seconds: float) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            httpx.get("http://127.0.0.1:18080/work", timeout=6)
        except httpx.HTTPError:
            pass
        time.sleep(0.25)


def _cli(args: list[str], env: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "failguard", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module")
def phase8_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["FAILGUARD_STALE_AFTER"] = "20"
    env["FAILGUARD_EXPERIMENT_CONFIG"] = str(EXPERIMENT_CONFIG)
    env["FAILGUARD_EXPERIMENT_TOKEN"] = "phase8-live-token"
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
        yield env
    finally:
        subprocess.run([sys.executable, "-m", "failguard", "experiment", "stop"], cwd=ROOT, env=env, capture_output=True, text=True)
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["docker", "compose", "start"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_validate_smoke_and_failing_health_check(phase8_stack):
    validated = _cli(["ci", "validate"], phase8_stack)
    assert validated.returncode == 0
    assert json.loads(validated.stdout)["ok"] is True

    verified = _cli(["ci", "verify"], phase8_stack)
    payload = json.loads(verified.stdout)
    assert verified.returncode == 0
    assert payload["ok"] is True

    failed = smoke_against_missing_endpoint()
    assert failed["ok"] is False


def smoke_against_missing_endpoint() -> dict:
    from failguard.ci import smoke

    return smoke(
        {
            "smoke": [
                {
                    "name": "stopped-endpoint",
                    "url": "http://127.0.0.1:18080/does-not-exist",
                    "expect_status": 200,
                    "block": True,
                }
            ]
        }
    )


def test_unauthorized_experiment_is_rejected(phase8_stack):
    denied = _cli(["experiment", "run", "cpu-alpha", "--confirm", "--target", "production-app"], phase8_stack)
    assert denied.returncode == 2
    assert "not authorized" in denied.stdout
    api = httpx.post(
        f"{QUERY}/v1/experiments/run",
        json={"scenario": "cpu-alpha", "confirm": True, "target": "failguard-ref"},
        timeout=5,
    )
    assert api.status_code == 403


def test_complete_experiment_suite_writes_report(phase8_stack):
    completed = subprocess.run(
        [sys.executable, "-m", "failguard", "experiment", "run", "--suite", "--confirm"],
        cwd=ROOT,
        env=phase8_stack,
        capture_output=True,
        text=True,
        check=False,
        timeout=360,
    )
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert REPORT.exists()
    assert report["total"] == 4
    assert {item["scenario"] for item in report["experiments"]} == {"cpu-alpha", "slow-beta", "http-beta", "crash-beta"}
    assert all(item["cleaned"] and item["recovered"] for item in report["experiments"])
    assert "detection_accuracy" in report
    assert "diagnosis_accuracy" in report
    assert "missed_faults" in report
    assert "incorrect_services" in report
    _wait(lambda: _ok("http://127.0.0.1:18080/work"), 20, "application did not return to normal")
    # The suite may record misses; the report itself is the required artifact.
    assert completed.returncode in {0, 1}


def test_emergency_stop_cleans_injected_fault(phase8_stack):
    runner = subprocess.Popen(
        [sys.executable, "-m", "failguard", "experiment", "run", "slow-beta", "--confirm"],
        cwd=ROOT,
        env=phase8_stack,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(6)
    stopped = _cli(["experiment", "stop"], phase8_stack)
    assert stopped.returncode == 0
    stdout, _stderr = runner.communicate(timeout=50)
    result = json.loads(stdout)
    assert result["aborted"] is True
    assert result["cleaned"] is True
    assert result["recovered"] is True
    _wait(lambda: _ok("http://127.0.0.1:18082/live"), 20, "beta did not recover after emergency stop")
    work = httpx.get("http://127.0.0.1:18080/work", timeout=5)
    assert work.status_code == 200
