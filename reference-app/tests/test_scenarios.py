from __future__ import annotations

import math
import subprocess
import threading
import time

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from runner.harness import BUSINESS, CONTROL, Harness
from runner.scenarios import load_scenario, load_scenarios
from tests.otlp_receiver import OtlpReceiver

pytestmark = pytest.mark.docker


def _docker_available() -> str:
    result = subprocess.run(["docker", "info"], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return result.stderr or result.stdout or "docker info failed"
    return ""


@pytest.fixture(scope="session")
def stack():
    problem = _docker_available()
    if problem:
        pytest.fail(f"Docker is required to validate the reference fixture.\n{problem}")
    receiver = OtlpReceiver()
    receiver.start()
    harness = Harness(receiver.container_endpoint)
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": "loadgen", "service.namespace": "failguard-ref"}
        )
    )
    provider.add_span_processor(
        SimpleSpanProcessor(
            OTLPSpanExporter(endpoint=f"{receiver.local_endpoint}/v1/traces", timeout=2)
        )
    )
    trace.set_tracer_provider(provider)
    try:
        harness.up()
    except Exception:
        receiver.stop()
        try:
            harness.down()
        except Exception:
            pass
        raise
    yield {"harness": harness, "receiver": receiver, "provider": provider}
    try:
        harness.down()
    finally:
        receiver.stop()


@pytest.fixture
def clean(stack):
    stack["harness"].reset()
    stack["receiver"].store.clear()
    yield stack
    stack["harness"].reset()
    stack["receiver"].store.clear()


def _find(node: dict, name: str) -> dict | None:
    if node.get("service") == name:
        return node
    for child in node.get("downstream") or []:
        found = _find(child, name)
        if found is not None:
            return found
    return None


def _live(service: str) -> int | None:
    last: int | None = None
    for _ in range(5):
        try:
            response = httpx.get(f"{BUSINESS[service]}/live", timeout=3)
        except httpx.HTTPError:
            last = None
            time.sleep(0.3)
            continue
        if response.status_code == 200:
            return 200
        last = response.status_code
        time.sleep(0.3)
    return last


def _traced_work(provider: TracerProvider) -> tuple[httpx.Response, str]:
    tracer = trace.get_tracer("loadgen")
    headers: dict[str, str] = {}
    with tracer.start_as_current_span("loadgen GET /work", kind=trace.SpanKind.CLIENT) as span:
        inject(headers)
        response = httpx.get(f"{BUSINESS['gateway']}/work", headers=headers, timeout=10)
        trace_id = format(span.get_span_context().trace_id, "032x")
    provider.force_flush(timeout_millis=3000)
    return response, trace_id


def _wait_named(store, trace_id: str, service: str, name: str, timeout: float = 6) -> list[dict]:
    deadline = time.time() + timeout
    spans: list[dict] = []
    while time.time() < deadline:
        spans = store.for_trace(trace_id)
        if _named(spans, service, name):
            return spans
        time.sleep(0.1)
    return spans


def _wait_spans(store, trace_id: str, needed: set[str], timeout: float = 6) -> list[dict]:
    deadline = time.time() + timeout
    spans: list[dict] = []
    while time.time() < deadline:
        spans = store.for_trace(trace_id)
        if needed <= {span["service"] for span in spans}:
            return spans
        time.sleep(0.1)
    return spans


def _summary(spans: list[dict]) -> str:
    lines = [
        f"{span['service']} {span['name']} {span['duration_ms']:.0f}ms"
        for span in spans
    ]
    return "\n".join(lines)


def _by_id(spans: list[dict]) -> dict[str, dict]:
    return {span["span_id"]: span for span in spans}


def _ancestors(span: dict, spans: list[dict]) -> list[dict]:
    indexed = _by_id(spans)
    found = []
    parent = span.get("parent_span_id") or ""
    seen: set[str] = set()
    while parent and parent not in seen:
        seen.add(parent)
        parent_span = indexed.get(parent)
        if parent_span is None:
            break
        found.append(parent_span)
        parent = parent_span.get("parent_span_id") or ""
    return found


def _servers(spans: list[dict], service: str) -> list[dict]:
    return [
        span
        for span in spans
        if span["name"] == "GET /work" and span["attributes"].get("ref.service") == service
    ]


def _named(spans: list[dict], service: str, name: str) -> list[dict]:
    return [span for span in spans if span["service"] == service and span["name"] == name]


def _assert_branch_split(spans: list[dict]) -> None:
    beta = _servers(spans, "beta")
    gamma = _servers(spans, "gamma")
    assert beta, f"missing beta server span\n{_summary(spans)}"
    assert gamma, f"missing gamma server span\n{_summary(spans)}"
    beta_services = {span["service"] for span in _ancestors(beta[0], spans)}
    gamma_services = {span["service"] for span in _ancestors(gamma[0], spans)}
    assert "alpha" in beta_services, _summary(spans)
    assert "gateway" in beta_services, _summary(spans)
    assert "gateway" in gamma_services, _summary(spans)
    assert "beta" not in gamma_services, _summary(spans)
    assert any(span["service"] == "loadgen" for span in spans)


def _core_rate(service: str, seconds: float = 1.0) -> float:
    before = httpx.get(f"{CONTROL[service]}/faults", timeout=2).json()
    time.sleep(seconds)
    after = httpx.get(f"{CONTROL[service]}/faults", timeout=2).json()
    if before.get("cpu_ticks") is None or after.get("clk_tck") in (None, 0):
        pytest.fail(f"{service} did not expose container CPU ticks: {after}")
    ticks = after["cpu_ticks"] - before["cpu_ticks"]
    return ticks / after["clk_tck"] / seconds


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[min(index, len(ordered) - 1)]


def _run_load(url: str, rps: float, seconds: float, concurrency: int) -> tuple[list[float], int]:
    latencies: list[float] = []
    errors = 0
    lock = threading.Lock()
    inflight = threading.Semaphore(concurrency)
    threads: list[threading.Thread] = []

    def issue() -> None:
        nonlocal errors
        inflight.acquire()
        try:
            started = time.perf_counter()
            failed = False
            try:
                response = httpx.get(url, timeout=5)
                failed = response.status_code != 200
            except httpx.HTTPError:
                failed = True
            elapsed = (time.perf_counter() - started) * 1000
            with lock:
                latencies.append(elapsed)
                errors += int(failed)
        finally:
            inflight.release()

    next_at = time.perf_counter()
    end = time.perf_counter() + seconds
    interval = 1 / rps
    while time.perf_counter() < end:
        thread = threading.Thread(target=issue)
        thread.start()
        threads.append(thread)
        next_at += interval
        pause = next_at - time.perf_counter()
        if pause > 0:
            time.sleep(pause)
    for thread in threads:
        thread.join(timeout=10)
    return latencies, errors


def _elapsed(node: dict | None, label: str) -> float:
    assert node is not None, f"missing {label} in the response tree"
    assert "elapsed_ms" in node, node
    return float(node["elapsed_ms"])


@pytest.mark.parametrize("scenario_id", [item.id for item in load_scenarios()], ids=lambda value: value)
def test_scenario_matches_ground_truth(scenario_id: str, clean: dict):
    scenario = load_scenario(scenario_id)
    harness: Harness = clean["harness"]
    store = clean["receiver"].store
    provider: TracerProvider = clean["provider"]
    mode = scenario.mode
    spec = scenario.expected_trace

    memory_before = {}
    if mode == "memory":
        for service in [spec["memory_service"], *spec["quiet_services"]]:
            memory_before[service] = httpx.get(f"{CONTROL[service]}/faults", timeout=2).json()["rss_bytes"]

    harness.apply(scenario)
    time.sleep(scenario.warmup_seconds)

    if mode == "baseline":
        latencies, errors = _run_load(f"{BUSINESS['gateway']}/work", scenario.load_rps, 4, 1)
        assert errors == 0, f"baseline errors={errors} samples={latencies}"
        assert latencies, "baseline produced no samples"
        p95 = _percentile(latencies, 95)
        assert p95 < spec["max_p95_ms"], f"baseline p95={p95:.1f}ms samples={latencies}"
        return

    if mode == "surge":
        base_lat, base_err = _run_load(f"{BUSINESS['gateway']}/work", scenario.load_rps, 3, 1)
        surge_lat, surge_err = _run_load(
            f"{BUSINESS['gateway']}/work", float(scenario.surge_rps or 0), 4, 8
        )
        assert base_err == 0, f"pre-surge errors={base_err}"
        assert surge_err == 0, f"surge errors={surge_err} samples={surge_lat}"
        achieved = len(surge_lat) / 4
        p95 = _percentile(surge_lat, 95) if surge_lat else math.inf
        assert achieved >= spec["min_achieved_rps"], f"achieved rps={achieved:.1f}"
        assert p95 < spec["max_p95_ms"], f"surge p95={p95:.1f}ms baseline_samples={base_lat}"
        return

    if mode == "cpu":
        hot = _core_rate(spec["cpu_service"])
        quiet = {service: _core_rate(service) for service in spec["quiet_services"]}
        assert hot >= spec["min_cores"], f"{spec['cpu_service']} cores={hot:.2f} quiet={quiet}"
        for service, rate in quiet.items():
            assert rate <= spec["max_quiet_cores"], f"{service} cores={rate:.2f} hot={hot:.2f}"

    if mode == "memory":
        deadline = time.time() + 10
        growth = 0
        while time.time() < deadline:
            current = httpx.get(
                f"{CONTROL[spec['memory_service']]}/faults", timeout=2
            ).json()["rss_bytes"]
            growth = current - memory_before[spec["memory_service"]]
            if growth >= spec["min_growth_bytes"]:
                break
            time.sleep(0.4)
        assert growth >= spec["min_growth_bytes"], f"rss growth={growth}"
        for service in spec["quiet_services"]:
            current = httpx.get(f"{CONTROL[service]}/faults", timeout=2).json()["rss_bytes"]
            peer_growth = current - memory_before[service]
            assert peer_growth < spec["max_peer_growth_bytes"], (
                f"{service} grew by {peer_growth} while {spec['memory_service']} grew by {growth}"
            )

    if mode == "crash":
        deadline = time.time() + 8
        while time.time() < deadline and _live(spec["crash_service"]) is not None:
            time.sleep(0.2)
        assert _live(spec["crash_service"]) is None
        for service in spec["live_services"]:
            assert _live(service) == 200, service
        for service in spec["healthy_services"]:
            response = httpx.get(f"{BUSINESS[service]}/work", timeout=5)
            assert response.status_code == 200, response.text
            assert response.json()["ok"] is True
        alpha = httpx.get(f"{BUSINESS['alpha']}/work", timeout=5)
        assert alpha.status_code == 502
        assert _find(alpha.json(), spec["crash_service"])["ok"] is False
        return

    response, trace_id = _traced_work(provider)
    body = response.json()
    needed = {"gateway", "loadgen"}
    if mode != "connection_exhaustion":
        needed |= {"alpha", "beta", "gamma"}
    spans = _wait_spans(store, trace_id, needed)
    assert body["trace_id"] == trace_id, body
    assert "loadgen" in scenario.excluded_from_ranking

    if mode in {"service_delay", "caller_delay"}:
        assert response.status_code == 200, body
        delay_node = _find(body, spec["delay_service"])
        assert _elapsed(delay_node, spec["delay_service"]) >= spec["min_delay_ms"]
        for service in spec["fast_services"]:
            assert _elapsed(_find(body, service), service) <= spec["max_fast_ms"], body
        assert _live("gateway") == 200
        delay_spans = _named(spans, spec["delay_service"], "injected_delay")
        assert delay_spans, _summary(spans)
        assert delay_spans[0]["duration_ms"] >= spec["min_delay_ms"], _summary(spans)
        for service in spec["fast_services"]:
            if service == "postgres":
                continue
            servers = _servers(spans, service)
            assert servers, _summary(spans)
            assert servers[0]["duration_ms"] <= spec["max_fast_ms"], _summary(spans)
        if mode == "service_delay":
            db_spans = _named(spans, spec["delay_service"], "postgresql.query")
            assert db_spans, _summary(spans)
            assert db_spans[0]["duration_ms"] <= spec["max_fast_ms"], _summary(spans)
            call = _named(spans, "alpha", "call beta")
            assert call and call[0]["duration_ms"] >= spec["min_delay_ms"], _summary(spans)
        else:
            beta = _servers(spans, "beta")
            assert beta and beta[0]["duration_ms"] <= spec["max_fast_ms"], _summary(spans)
        _assert_branch_split(spans)
        return

    if mode == "db_delay":
        assert response.status_code == 200, body
        for service in spec["db_slow_services"]:
            assert _elapsed(_find(body, service), service) >= spec["min_delay_ms"], body
            db_spans = _named(spans, service, "postgresql.query")
            assert db_spans and db_spans[0]["duration_ms"] >= spec["min_delay_ms"], _summary(spans)
        assert not any(span["name"] == "injected_delay" for span in spans), _summary(spans)
        _assert_branch_split(spans)
        return

    if mode == "errors":
        assert response.status_code == 502, body
        failed = _find(body, spec["error_service"])
        assert failed is not None and failed["ok"] is False, body
        for service in spec["healthy_services"]:
            assert _find(body, service)["ok"] is True, body
            assert _elapsed(_find(body, service), service) <= spec["max_fast_ms"]
        assert _live("gateway") == 200
        _assert_branch_split(spans)
        return

    if mode == "connection_exhaustion":
        assert _live("gateway") == 200
        for service in spec["failing_services"]:
            direct = httpx.get(f"{BUSINESS[service]}/work", timeout=5)
            assert direct.status_code == 503, direct.text
            assert direct.json()["ok"] is False
        gateway = httpx.get(f"{BUSINESS['gateway']}/work", timeout=8)
        tree = gateway.json()
        assert gateway.status_code == 502, tree
        for service in spec["failing_services"]:
            node = _find(tree, service)
            assert node is not None and node["ok"] is False, tree
        return

    if mode == "cpu":
        assert response.status_code == 200, body
        assert _elapsed(_find(body, spec["cpu_service"]), spec["cpu_service"]) >= spec["min_spin_ms"]
        for service in spec["quiet_services"]:
            assert _elapsed(_find(body, service), service) <= spec["max_fast_ms"], body
        spans = _wait_named(store, trace_id, spec["cpu_service"], "cpu_spin")
        spins = _named(spans, spec["cpu_service"], "cpu_spin")
        assert spins and spins[0]["duration_ms"] >= spec["min_spin_ms"], (
            f"elapsed={_find(body, spec['cpu_service'])}\n{_summary(spans)}"
        )
        assert not _named(spans, spec["quiet_services"][0], "cpu_spin"), _summary(spans)
        _assert_branch_split(spans)
        return

    if mode == "memory":
        assert response.status_code == 200, body
        assert body["ok"] is True
        return

    if mode == "concurrent":
        assert response.status_code == 502, body
        failed = _find(body, spec["error_service"])
        assert failed is not None and failed["ok"] is False, body
        hot = _core_rate(spec["cpu_service"])
        assert hot >= spec["min_cores"], f"gamma cores={hot:.2f}"
        spans = _wait_named(store, trace_id, spec["cpu_service"], "cpu_spin")
        spins = _named(spans, spec["cpu_service"], "cpu_spin")
        assert spins and spins[0]["duration_ms"] >= spec["min_spin_ms"], (
            f"body={body}\n{_summary(spans)}"
        )
        _assert_branch_split(spans)
        return

    pytest.fail(f"unhandled mode {mode}")
