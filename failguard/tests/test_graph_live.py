"""Live Phase 4 checks. Expected edges are asserted here, not inside FailGuard."""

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


@pytest.fixture(scope="module")
def graph_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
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
        for _ in range(8):
            httpx.get("http://127.0.0.1:18080/work", timeout=5)
        _wait(
            lambda: httpx.get(f"{QUERY}/v1/graph", timeout=3).json().get("edges"),
            30,
            "dependency graph stayed empty",
        )
        yield
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["docker", "compose", "down"], cwd=REFERENCE, capture_output=True, text=True)
        subprocess.run(["docker", "compose", "down"], cwd=FAILGUARD, capture_output=True, text=True)


def test_live_graph_learns_reference_calls(graph_stack):
    graph = httpx.get(f"{QUERY}/v1/graph", timeout=3).json()
    edges = {(edge["source"], edge["target"]): edge for edge in graph["edges"]}
    for pair in (("gateway", "alpha"), ("gateway", "gamma"), ("alpha", "beta")):
        assert pair in edges, edges
        assert edges[pair]["status"] == "observed"
        assert "trace" in edges[pair]["provenance"]
    assert ("gamma", "beta") not in edges
    database_edges = [edge for edge in graph["edges"] if edge["source"] in {"beta", "gamma"} and edge["target"] not in {"alpha", "beta", "gamma", "gateway"}]
    assert database_edges
    assert all(edge["status"] == "observed" for edge in database_edges)


def test_live_trace_analysis_reports_wait_and_self_time(graph_stack):
    response = httpx.get("http://127.0.0.1:18080/work", timeout=5)
    trace_id = response.headers["X-Trace-Id"]
    analysis = _wait(
        lambda: _complete_analysis(trace_id),
        20,
        "trace analysis did not become complete",
    )
    gateway = next(item for item in analysis["spans"] if item["service"] == "gateway" and item["name"] == "GET /work")
    assert gateway["duration_ms"] > 0
    assert gateway["downstream_wait_ms"] > 0
    assert gateway["self_time_ms"] >= 0
    services = {item["service"] for item in analysis["critical_path"]}
    assert "gateway" in services
    assert analysis["status"] in {"ok", "incomplete"}


def test_slow_beta_changes_trace_timing_without_ranking_cause(graph_stack):
    httpx.post("http://127.0.0.1:19092/faults", json={"delay_ms": 800}, timeout=3)
    try:
        response = httpx.get("http://127.0.0.1:18080/work", timeout=6)
        trace_id = response.headers["X-Trace-Id"]
        analysis = _wait(lambda: _complete_analysis(trace_id), 20, "slow trace was not analysed")
        beta = next(item for item in analysis["spans"] if item["service"] == "beta" and item["name"] == "GET /work")
        gamma = next(item for item in analysis["spans"] if item["service"] == "gamma" and item["name"] == "GET /work")
        assert beta["duration_ms"] >= 650
        assert gamma["duration_ms"] < 350
        context = httpx.get(f"{QUERY}/v1/context", timeout=3).json()
        assert "graph" in context
        assert "anomalies" in context
        assert "root_cause" not in context
    finally:
        httpx.delete("http://127.0.0.1:19092/faults", timeout=3)


def _complete_analysis(trace_id: str):
    analysis = httpx.get(f"{QUERY}/v1/traces/{trace_id}/analysis", timeout=3).json()
    services = {item.get("service") for item in analysis.get("spans") or []}
    if {"gateway", "alpha", "beta", "gamma"} <= services:
        return analysis
    return None
