"""Live Phase 5 evaluation. Scenario labels are used only to score results."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "reference-app"
FAILGUARD = ROOT / "failguard"
QUERY = "http://127.0.0.1:8090"
CONTROL = {
    "gateway": "http://127.0.0.1:19090",
    "alpha": "http://127.0.0.1:19091",
    "beta": "http://127.0.0.1:19092",
    "gamma": "http://127.0.0.1:19093",
}
REPORT = FAILGUARD / "reports" / "phase5-diagnosis.json"
OBSERVED_ALIAS = {"refdb": "postgres"}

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


def _traffic(seconds: float, timeout: float = 5.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            httpx.get("http://127.0.0.1:18080/work", timeout=timeout)
        except httpx.HTTPError:
            pass
        time.sleep(0.25)


def _load_scenario(scenario_id: str) -> dict:
    path = REFERENCE / "scenarios" / f"{scenario_id}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _apply(scenario: dict) -> None:
    for action in scenario.get("actions") or []:
        if "service" in action:
            try:
                httpx.post(f"{CONTROL[action['service']]}/faults", json=action["fault"], timeout=3)
            except httpx.HTTPError:
                if not action["fault"].get("crash"):
                    raise
        database = action.get("database") or {}
        if "query_delay_ms" in database:
            _psql(f"UPDATE ref_fault SET query_delay_ms = {int(database['query_delay_ms'])} WHERE id = 1")
        if database.get("exhaust_connections") is True:
            _psql("ALTER USER refapp CONNECTION LIMIT 0")


def _reset() -> None:
    _psql("ALTER USER refapp CONNECTION LIMIT -1")
    _psql("UPDATE ref_fault SET query_delay_ms = 0 WHERE id = 1")
    env = os.environ.copy()
    env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(["docker", "compose", "start"], cwd=REFERENCE, env=env, capture_output=True, text=True)
    _wait(lambda: _ok("http://127.0.0.1:18082/live"), 40, "beta did not return")
    _traffic(8)
    for url in CONTROL.values():
        try:
            httpx.delete(f"{url}/faults", timeout=2)
        except httpx.HTTPError:
            pass
    _traffic(12)
    _wait(
        lambda: not httpx.get(f"{QUERY}/v1/anomalies", timeout=3).json().get("open"),
        40,
        "anomalies did not recover",
    )


def _psql(sql: str) -> None:
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "ref",
            "-d",
            "ref",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        cwd=REFERENCE,
        check=True,
        capture_output=True,
        text=True,
    )


def _canonical(name: str) -> str:
    return OBSERVED_ALIAS.get(name, name)


def _diagnose() -> dict:
    return httpx.post(f"{QUERY}/v1/diagnose", timeout=5).json()


def _score(scenario: dict, diagnosis: dict) -> dict:
    origins = [_canonical(name) for name in scenario.get("origins") or []]
    predicted = [_canonical(item["node"]) for item in diagnosis.get("causes") or []]
    expected_down = [item["service"] for item in scenario.get("downstream_effects") or []]
    affected = [_canonical(name) for name in diagnosis.get("affected_services") or []]
    blamed = [name for name in predicted if name not in origins]
    if not origins:
        correct = diagnosis.get("status") in {"no_incident", "inconclusive"} and not predicted
        top1 = correct
        top3 = correct
    elif diagnosis.get("status") == "inconclusive":
        correct = False
        top1 = False
        top3 = False
    else:
        correct = set(predicted) == set(origins)
        top1 = bool(predicted) and predicted[0] in origins
        top3 = set(origins) <= set(predicted[:3]) or set(predicted) == set(origins)
    return {
        "actual": origins,
        "predicted": predicted,
        "correct": correct,
        "top1": top1,
        "top3": top3,
        "status": diagnosis.get("status"),
        "inconclusive": diagnosis.get("status") == "inconclusive",
        "downstream_expected": expected_down,
        "downstream_identified": [name for name in expected_down if name in affected],
        "downstream_missed": [name for name in expected_down if name not in affected],
        "incorrectly_blamed": blamed,
        "affected": affected,
    }


@pytest.fixture(scope="module")
def diagnosis_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["FAILGUARD_STALE_AFTER"] = "20"
    subprocess.run(["docker", "compose", "up", "-d"], cwd=FAILGUARD, check=True, capture_output=True, text=True)
    server = subprocess.Popen([sys.executable, "-m", "failguard", "serve"], cwd=ROOT, env=env)
    ref_env = os.environ.copy()
    ref_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(
        ["docker", "compose", "up", "-d", "--build"],
        cwd=REFERENCE,
        env=ref_env,
        check=True,
        capture_output=True,
        text=True,
    )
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
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_live_scenario_diagnosis(diagnosis_stack):
    report = {"scenarios": {}, "correct": 0, "incorrect": 0, "inconclusive": 0, "top1": 0, "top3": 0}
    _traffic(12)
    baseline = _diagnose()
    report["scenarios"]["baseline"] = {
        **_score(_load_scenario("baseline"), baseline),
        "diagnosis": _brief(baseline),
    }

    surge = _load_scenario("surge")
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            httpx.get("http://127.0.0.1:18080/work", timeout=5)
        except httpx.HTTPError:
            pass
    diagnosed = _diagnose()
    report["scenarios"]["surge"] = {**_score(surge, diagnosed), "diagnosis": _brief(diagnosed)}

    for scenario_id in (
        "slow-beta",
        "delay-alpha",
        "cpu-alpha",
        "memory-gamma",
        "http-beta",
        "crash-beta",
        "slow-db",
        "db-pool",
        "concurrent",
    ):
        scenario = _load_scenario(scenario_id)
        _apply(scenario)
        _traffic(40, timeout=6)
        diagnosis = _diagnose()
        scored = _score(scenario, diagnosis)
        report["scenarios"][scenario_id] = {**scored, "diagnosis": _brief(diagnosis)}
        _reset()

    for item in report["scenarios"].values():
        if item["inconclusive"] and item["actual"]:
            report["inconclusive"] += 1
        elif item["correct"]:
            report["correct"] += 1
        else:
            report["incorrect"] += 1
        report["top1"] += int(item["top1"])
        report["top3"] += int(item["top3"])

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("correct", "incorrect", "inconclusive", "top1", "top3")}, indent=2))
    assert report["scenarios"], "evaluation produced no scenario results"


def _brief(diagnosis: dict) -> dict:
    return {
        "status": diagnosis.get("status"),
        "confidence": diagnosis.get("confidence"),
        "causes": [item.get("node") for item in diagnosis.get("causes") or []],
        "affected_services": diagnosis.get("affected_services"),
        "reasons": diagnosis.get("reasons"),
    }
