"""Live Phase 3 evaluation. Scenario labels are used only to score results."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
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
REPORT = FAILGUARD / "reports" / "phase3-detection.json"

pytestmark = pytest.mark.docker

EXPECTED = {
    "slow-beta": [("beta", {"latency_ms", "multivariate"})],
    "delay-alpha": [("alpha", {"latency_ms", "multivariate"})],
    "cpu-alpha": [("alpha", {"cpu_percent", "multivariate"})],
    "memory-gamma": [("gamma", {"memory_rss_bytes", "memory_slope_bytes_per_s", "multivariate"})],
    "http-beta": [("beta", {"error_rate", "multivariate"})],
    "crash-beta": [("beta", {"health", "multivariate"})],
    "slow-db": [("beta", {"latency_ms", "multivariate"}), ("gamma", {"latency_ms", "multivariate"})],
    "db-pool": [("beta", {"error_rate", "multivariate"}), ("gamma", {"error_rate", "multivariate"})],
    "concurrent": [("beta", {"error_rate", "multivariate"}), ("gamma", {"cpu_percent", "multivariate"})],
}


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


def _surge(seconds: float, workers: int = 8) -> None:
    stop = time.time() + seconds

    def loop() -> None:
        while time.time() < stop:
            try:
                httpx.get("http://127.0.0.1:18080/work", timeout=5)
            except httpx.HTTPError:
                pass

    threads = [threading.Thread(target=loop, daemon=True) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def _coverage():
    return httpx.get(f"{QUERY}/v1/coverage", timeout=3).json()


def _anomalies():
    return httpx.get(f"{QUERY}/v1/anomalies", timeout=3).json()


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
    _wait(
        lambda: httpx.get(f"{QUERY}/v1/services/beta/metrics/http.server.request.count", timeout=3).json().get("status")
        == "ok",
        25,
        "beta request metrics did not recover",
    )
    _traffic(12)
    _wait(
        lambda: not any(
            item["service"] == "beta" and item["signal"] in {"error_rate", "health", "latency_ms"}
            for item in _anomalies().get("open", [])
        ),
        30,
        "beta anomalies did not recover",
    )
    for url in CONTROL.values():
        try:
            httpx.delete(f"{url}/faults", timeout=2)
        except httpx.HTTPError:
            pass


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


@pytest.fixture(scope="module")
def detection_stack():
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
            coverage = _coverage().get("coverage", {})
            if coverage.get("beta", {}).get("status") in {"healthy", "anomalous"}:
                break
        else:
            raise AssertionError(f"detector did not finish warmup: {_coverage()}")
        yield
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_live_scenario_detection(detection_stack):
    report = {
        "baseline": {},
        "surge": {},
        "scenarios": {},
        "false_positives": [],
        "missed_detections": [],
        "rule_hits": 0,
        "isolation_forest_hits": 0,
    }
    _traffic(12)
    baseline_events = _anomalies()["anomalies"]
    report["baseline"] = _summarize(baseline_events)
    for event in baseline_events:
        report["false_positives"].append({"phase": "baseline", **_brief(event)})

    surge = _load_scenario("surge")
    _surge(12)
    surge_events = [event for event in _anomalies()["anomalies"] if event["id"] > _max_id(baseline_events)]
    report["surge"] = _summarize(surge_events)
    for event in surge_events:
        if event["signal"] in {"latency_ms", "error_rate", "cpu_percent", "health"}:
            report["false_positives"].append({"phase": "surge", **_brief(event)})

    seen = _max_id(_anomalies()["anomalies"])
    for scenario_id, expected in EXPECTED.items():
        scenario = _load_scenario(scenario_id)
        started = time.time()
        _apply(scenario)
        _traffic(40, timeout=6)
        snapshot = _anomalies()
        new_events = [
            event
            for event in snapshot["anomalies"]
            if event["id"] > seen and event["start_time"] >= started
        ]
        open_events = [
            event
            for event in snapshot.get("open", [])
            if event["start_time"] >= started
        ]
        seen = _max_id(snapshot["anomalies"])
        detected = []
        missed = []
        for service, signals in expected:
            match = [
                event
                for event in new_events + open_events
                if event["service"] == service and event["signal"] in signals
            ]
            if match:
                detected.append({"service": service, "delay_s": round(match[0]["start_time"] - started, 2), "event": _brief(match[0])})
            else:
                missed.append({"scenario": scenario_id, "service": service, "signals": sorted(signals)})
        unaffected = set(scenario.get("unaffected") or [])
        false_positives = [
            _brief(event)
            for event in new_events
            if event["service"] in unaffected and event["detector"].startswith("rules.")
        ]
        report["scenarios"][scenario_id] = {
            "detected": detected,
            "missed": missed,
            "false_positives": false_positives,
            "events": [_brief(event) for event in new_events],
        }
        report["missed_detections"].extend(missed)
        report["false_positives"].extend({"phase": scenario_id, **item} for item in false_positives)
        report["rule_hits"] += sum(1 for event in new_events if str(event["detector"]).startswith("rules."))
        report["isolation_forest_hits"] += sum(1 for event in new_events if event["detector"] == "isolation_forest")
        _reset()
        _traffic(10)

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("false_positives", "missed_detections", "rule_hits", "isolation_forest_hits")}, indent=2))
    assert report["scenarios"], "evaluation produced no scenario results"


def _max_id(events: list[dict]) -> int:
    return max((event["id"] for event in events), default=0)


def _brief(event: dict) -> dict:
    return {
        "id": event["id"],
        "service": event["service"],
        "signal": event["signal"],
        "detector": event["detector"],
        "reason": event["reason"],
        "observed_value": event.get("observed_value"),
        "score_is_probability": event.get("score_is_probability"),
    }


def _summarize(events: list[dict]) -> dict:
    return {"count": len(events), "events": [_brief(event) for event in events]}
