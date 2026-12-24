from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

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


@pytest.fixture(scope="session")
def monitoring_stack():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["FAILGUARD_STALE_AFTER"] = "20"
    subprocess.run(
        ["docker", "compose", "up", "-d"],
        cwd=FAILGUARD,
        check=True,
        capture_output=True,
        text=True,
    )
    server = subprocess.Popen(
        [sys.executable, "-m", "failguard", "serve"],
        cwd=ROOT,
        env=env,
    )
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
        _wait(
            lambda: _ok("http://127.0.0.1:13133/"),
            40,
            "collector did not become healthy",
        )
        _wait(lambda: _ok(f"{QUERY}/v1/self"), 20, "query API did not start")
        _wait(lambda: _ok("http://127.0.0.1:18080/live"), 60, "gateway did not start")
        for _ in range(6):
            httpx.get("http://127.0.0.1:18080/work", timeout=5)
        _wait(
            lambda: httpx.get(
                f"{QUERY}/v1/services/gateway/metrics/http.server.request.count", timeout=3
            ).json().get("status")
            == "ok",
            30,
            "request metrics did not arrive",
        )
        _wait(
            lambda: httpx.get(f"{QUERY}/v1/services/alpha/resources", timeout=3).json().get("status") == "ok",
            40,
            "resource samples did not arrive",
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


def _ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def test_request_metrics_identify_the_service(monitoring_stack):
    point = httpx.get(f"{QUERY}/v1/services/beta/metrics/http.server.request.count", timeout=3).json()
    assert point["status"] == "ok"
    assert point["service"] == "beta"
    assert point["namespace"] == "failguard-ref"
    assert point["environment"] == "fixture"
    assert point["value"] >= 1


def test_histogram_keeps_buckets(monitoring_stack):
    point = httpx.get(
        f"{QUERY}/v1/services/gateway/metrics/http.server.request.duration", timeout=3
    ).json()
    assert point["status"] == "ok"
    assert point["kind"] == "histogram"
    assert point["count"] >= 1
    assert sum(point["bucket_counts"]) == point["count"]
    assert len(point["bucket_counts"]) == len(point["explicit_bounds"]) + 1


def test_trace_context_crosses_services(monitoring_stack):
    response = httpx.get("http://127.0.0.1:18080/work", timeout=5)
    trace_id = response.headers["X-Trace-Id"]
    spans = _wait(
        lambda: httpx.get(f"{QUERY}/v1/traces/{trace_id}", timeout=3).json().get("spans") or None,
        15,
        "trace was not queryable",
    )
    services = {span["service"] for span in spans}
    assert {"gateway", "alpha", "beta", "gamma"} <= services
    beta = next(span for span in spans if span["service"] == "beta" and span["name"] == "GET /work")
    parents = {span["span_id"]: span for span in spans}
    parent = parents.get(beta["parent_span_id"])
    assert parent is not None
    assert beta["start_time_unix_nano"] > 0
    assert beta["end_time_unix_nano"] >= beta["start_time_unix_nano"]


def test_resources_include_cpu_memory_and_network(monitoring_stack):
    sample = httpx.get(f"{QUERY}/v1/services/gamma/resources", timeout=3).json()
    assert sample["status"] == "ok"
    assert sample["cpu_percent"] is not None
    assert sample["memory_rss_bytes"] > 0
    assert sample["network_rx_bytes"] is not None
    assert sample["container_id"]
    assert sample["sockets"] is None or sample["sockets"] >= 0


def test_health_check_is_separate_from_request_metrics(monitoring_stack):
    health = _wait(
        lambda: httpx.get(f"{QUERY}/v1/services/gateway/health", timeout=3).json()
        if httpx.get(f"{QUERY}/v1/services/gateway/health", timeout=3).json().get("status") == "up"
        else None,
        15,
        "gateway health check missing",
    )
    assert health["check"] == "http"
    assert health["status"] == "up"


def test_unknown_metric_is_not_zero(monitoring_stack):
    point = httpx.get(f"{QUERY}/v1/services/gateway/metrics/does.not.exist", timeout=3).json()
    assert point["status"] == "unknown"
    assert point["value"] is None


def test_slow_dependency_is_visible_in_telemetry(monitoring_stack):
    httpx.post("http://127.0.0.1:19092/faults", json={"delay_ms": 800}, timeout=3)
    try:
        before_beta = httpx.get(
            f"{QUERY}/v1/services/beta/metrics/http.server.request.duration", timeout=3
        ).json()
        before_gamma = httpx.get(
            f"{QUERY}/v1/services/gamma/metrics/http.server.request.duration", timeout=3
        ).json()
        httpx.get("http://127.0.0.1:18080/work", timeout=5)
        beta_mean = _wait(
            lambda: _delta_mean("beta", before_beta),
            15,
            "beta histogram did not update",
        )
        gamma_mean = _wait(
            lambda: _delta_mean("gamma", before_gamma),
            15,
            "gamma histogram did not update",
        )
        assert beta_mean >= 650, beta_mean
        assert gamma_mean < 350, gamma_mean
    finally:
        httpx.delete("http://127.0.0.1:19092/faults", timeout=3)


def _delta_mean(service: str, before: dict):
    point = httpx.get(
        f"{QUERY}/v1/services/{service}/metrics/http.server.request.duration", timeout=3
    ).json()
    previous_count = before.get("count") or 0
    if point.get("status") != "ok" or point.get("count", 0) <= previous_count:
        return None
    delta_count = point["count"] - previous_count
    delta_sum = point["sum"] - (before.get("sum") or 0)
    return delta_sum / delta_count


def test_service_identity_survives_container_recreation(monitoring_stack):
    before = httpx.get(f"{QUERY}/v1/services/alpha/resources", timeout=3).json()["container_id"]
    env = os.environ.copy()
    env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://host.docker.internal:4318"
    subprocess.run(
        ["docker", "compose", "up", "-d", "--force-recreate", "--no-deps", "alpha"],
        cwd=REFERENCE,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    _wait(lambda: _ok("http://127.0.0.1:18081/live"), 40, "alpha did not return")
    httpx.get("http://127.0.0.1:18081/work", timeout=5)
    after = _wait(
        lambda: _new_container("alpha", before),
        40,
        "alpha container id did not change",
    )
    assert after["service"] == "alpha"
    metric = _wait(
        lambda: httpx.get(
            f"{QUERY}/v1/services/alpha/metrics/http.server.request.count", timeout=3
        ).json()
        if httpx.get(
            f"{QUERY}/v1/services/alpha/metrics/http.server.request.count", timeout=3
        ).json().get("status")
        == "ok"
        else None,
        20,
        "alpha metrics missing after recreation",
    )
    assert metric["service"] == "alpha"
    events = httpx.get(f"{QUERY}/v1/events", timeout=3).json()["events"]
    assert any(event["type"] == "container_recreated" and event["service"] == "alpha" for event in events)


def _new_container(service: str, previous: str):
    sample = httpx.get(f"{QUERY}/v1/services/{service}/resources", timeout=3).json()
    if sample.get("status") == "ok" and sample.get("container_id") and sample["container_id"] != previous:
        return sample
    return None


def test_collector_outage_does_not_stop_the_application(monitoring_stack):
    subprocess.run(["docker", "compose", "stop"], cwd=FAILGUARD, check=True, capture_output=True, text=True)
    try:
        response = httpx.get("http://127.0.0.1:18080/work", timeout=5)
        assert response.status_code == 200
        assert response.json()["ok"] is True
    finally:
        subprocess.run(["docker", "compose", "start"], cwd=FAILGUARD, check=True, capture_output=True, text=True)
        _wait(lambda: _ok("http://127.0.0.1:13133/"), 30, "collector did not restart")


def test_sensitive_span_attribute_is_redacted(monitoring_stack):
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    name = resource_spans.resource.attributes.add()
    name.key = "service.name"
    name.value.string_value = "gateway"
    span = resource_spans.scope_spans.add().spans.add()
    span.trace_id = bytes.fromhex("ab" * 16)
    span.span_id = bytes.fromhex("cd" * 8)
    span.name = "redaction-check"
    span.start_time_unix_nano = 1_000_000
    span.end_time_unix_nano = 2_000_000
    secret = span.attributes.add()
    secret.key = "http.request.header.authorization"
    secret.value.string_value = "Bearer secret-token"
    posted = httpx.post(
        "http://127.0.0.1:4318/v1/traces",
        content=request.SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
        timeout=5,
    )
    assert posted.status_code == 200
    spans = _wait(
        lambda: httpx.get(f"{QUERY}/v1/traces/{'ab' * 16}", timeout=3).json().get("spans") or None,
        15,
        "redaction trace did not arrive",
    )
    attributes = spans[0]["attributes"]
    assert "http.request.header.authorization" not in attributes
    assert "secret-token" not in str(spans)


def test_doctor_reports_ready_integrations(monitoring_stack):
    result = subprocess.run(
        [sys.executable, "-m", "failguard", "doctor"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_monitoring_overhead_is_measured(monitoring_stack):
    own = httpx.get(f"{QUERY}/v1/self", timeout=3).json()
    container = subprocess.run(
        ["docker", "compose", "ps", "-q", "otel-collector"],
        cwd=FAILGUARD,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    stats = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
        capture_output=True,
        text=True,
        check=False,
    )
    print(f"failguard_rss_bytes={own['rss_bytes']} collector_mem={stats.stdout.strip()}")
    assert own["rss_bytes"] > 0
    assert own["rss_bytes"] < 512 * 1024 * 1024
    assert stats.returncode == 0 and stats.stdout.strip()
