from pathlib import Path

from failguard.diagnose import investigate
from failguard.graph import build_graph


def _span(
    span_id: str,
    service: str,
    *,
    parent: str = "",
    kind: int = 2,
    start: int = 1_000_000,
    end: int = 2_000_000,
    name: str = "op",
    attributes: dict | None = None,
    trace_id: str = "t1",
    error: bool = False,
) -> dict:
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent,
        "service": service,
        "name": name,
        "kind": kind,
        "status_code": 2 if error else 0,
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
        "duration_ms": (end - start) / 1_000_000,
        "attributes": attributes or {},
        "ingestion_time": start / 1_000_000_000,
    }


def _anomaly(service: str, signal: str, start: float = 10.0, event_id: int = 1) -> dict:
    return {
        "id": event_id,
        "service": service,
        "signal": signal,
        "detector": f"rules.{signal}",
        "reason": f"{service} {signal}",
        "start_time": start,
        "end_time": None,
    }


def _health(**overrides) -> dict:
    health = {
        "gateway": {"status": "up"},
        "alpha": {"status": "up"},
        "beta": {"status": "up"},
        "gamma": {"status": "up"},
    }
    health.update(overrides)
    return health


def _run(spans, anomalies, health=None):
    graph = build_graph(spans).snapshot()
    return investigate(
        anomalies=anomalies,
        open_anomalies=anomalies,
        spans=spans,
        graph=graph,
        health=health or _health(),
        coverage={},
        now=20.0,
    )


def _slow_beta_spans():
    return [
        _span("g", "gateway", start=0, end=820_000_000, name="GET /work"),
        _span("ga", "gateway", parent="g", kind=3, start=1_000_000, end=810_000_000, name="call alpha"),
        _span("gg", "gateway", parent="g", kind=3, start=1_000_000, end=20_000_000, name="call gamma"),
        _span("a", "alpha", parent="ga", start=2_000_000, end=808_000_000, name="GET /work"),
        _span("ab", "alpha", parent="a", kind=3, start=3_000_000, end=806_000_000, name="call beta"),
        _span("b", "beta", parent="ab", start=4_000_000, end=804_000_000, name="GET /work"),
        _span("bd", "beta", parent="b", kind=3, start=5_000_000, end=10_000_000, name="postgresql.query", attributes={"db.system": "postgresql", "peer.service": "refdb"}),
        _span("bi", "beta", parent="b", kind=1, start=11_000_000, end=801_000_000, name="injected_delay"),
        _span("y", "gamma", parent="gg", start=2_000_000, end=18_000_000, name="GET /work"),
        _span("yd", "gamma", parent="y", kind=3, start=3_000_000, end=8_000_000, name="postgresql.query", attributes={"db.system": "postgresql", "peer.service": "refdb"}),
    ]


def test_slow_dependency_ranks_callee_above_waiting_caller():
    result = _run(
        _slow_beta_spans(),
        [
            _anomaly("gateway", "latency_ms", 12, 1),
            _anomaly("alpha", "latency_ms", 11, 2),
            _anomaly("beta", "latency_ms", 13, 3),
        ],
    )
    assert result["status"] == "diagnosed"
    assert result["causes"][0]["node"] == "beta"
    assert "gateway" in result["affected_services"]
    assert "alpha" in result["affected_services"]
    assert "gateway" not in {item["node"] for item in result["causes"]}


def test_caller_local_delay_ranks_caller():
    spans = [
        _span("g", "gateway", start=0, end=820_000_000, name="GET /work"),
        _span("ga", "gateway", parent="g", kind=3, start=1_000_000, end=810_000_000, name="call alpha"),
        _span("a", "alpha", parent="ga", start=2_000_000, end=808_000_000, name="GET /work"),
        _span("ai", "alpha", parent="a", kind=1, start=3_000_000, end=803_000_000, name="injected_delay"),
        _span("ab", "alpha", parent="a", kind=3, start=804_000_000, end=807_000_000, name="call beta"),
        _span("b", "beta", parent="ab", start=805_000_000, end=806_500_000, name="GET /work"),
    ]
    result = _run(spans, [_anomaly("gateway", "latency_ms", 11, 1), _anomaly("alpha", "latency_ms", 12, 2)])
    assert result["causes"][0]["node"] == "alpha"
    assert "beta" not in {item["node"] for item in result["causes"]}


def test_shared_database_slowdown_is_considered():
    spans = [
        _span("b", "beta", start=0, end=820_000_000, name="GET /work"),
        _span("bd", "beta", parent="b", kind=3, start=1_000_000, end=810_000_000, name="postgresql.query", attributes={"db.system": "postgresql", "peer.service": "refdb"}),
        _span("y", "gamma", start=0, end=820_000_000, name="GET /work", trace_id="t2"),
        _span("yd", "gamma", parent="y", kind=3, start=1_000_000, end=810_000_000, name="postgresql.query", attributes={"db.system": "postgresql", "peer.service": "refdb"}, trace_id="t2"),
    ]
    result = _run(spans, [_anomaly("beta", "latency_ms", 11, 1), _anomaly("gamma", "latency_ms", 11, 2)])
    assert result["causes"][0]["node"] == "refdb"
    assert result["causes"][0]["kind"] == "database"
    assert "beta" in result["affected_services"]
    assert "gamma" in result["affected_services"]


def test_concurrent_faults_return_two_candidates():
    spans = [
        _span("b", "beta", start=0, end=5_000_000, name="GET /work", error=True),
        _span("y", "gamma", start=0, end=220_000_000, name="GET /work", trace_id="t2"),
        _span("yc", "gamma", parent="y", kind=1, start=1_000_000, end=210_000_000, name="cpu_spin", trace_id="t2"),
    ]
    result = _run(
        spans,
        [_anomaly("beta", "error_rate", 11, 1), _anomaly("gamma", "cpu_percent", 12, 2)],
    )
    names = {item["node"] for item in result["causes"]}
    assert names == {"beta", "gamma"}


def test_missing_traces_are_inconclusive_for_latency_only():
    result = investigate(
        anomalies=[_anomaly("gateway", "latency_ms"), _anomaly("beta", "latency_ms", event_id=2)],
        open_anomalies=[_anomaly("gateway", "latency_ms"), _anomaly("beta", "latency_ms", event_id=2)],
        spans=[],
        graph={"nodes": [], "edges": []},
        health=_health(),
        coverage={},
        now=20.0,
    )
    assert result["status"] == "inconclusive"
    assert result["causes"] == []


def test_first_anomaly_is_not_forced_as_cause():
    result = _run(
        _slow_beta_spans(),
        [
            _anomaly("gateway", "latency_ms", 5, 1),
            _anomaly("beta", "latency_ms", 15, 2),
        ],
    )
    assert result["causes"][0]["node"] == "beta"


def test_crash_uses_health_when_traces_are_incomplete():
    spans = [
        _span("g", "gateway", start=0, end=8_000_000, name="GET /work", error=True),
        _span("ga", "gateway", parent="g", kind=3, start=1_000_000, end=7_000_000, name="call alpha", error=True),
        _span("a", "alpha", parent="ga", start=2_000_000, end=6_000_000, name="GET /work", error=True),
        _span("ab", "alpha", parent="a", kind=3, start=3_000_000, end=5_000_000, name="call beta", error=True, attributes={"ref.peer": "beta"}),
    ]
    result = _run(
        spans,
        [_anomaly("beta", "health", 11, 1), _anomaly("alpha", "error_rate", 12, 2), _anomaly("gateway", "error_rate", 13, 3)],
        health=_health(beta={"status": "down"}),
    )
    assert result["causes"][0]["node"] == "beta"


def test_majority_recent_traces_outrank_leftover_slow_spans():
    leftover = [{**span, "trace_id": "old"} for span in _slow_beta_spans()]
    current = []
    for copy in range(3):
        current.extend(
            [
                _span("g", "gateway", start=0, end=820_000_000, name="GET /work", trace_id=f"new{copy}"),
                _span("ga", "gateway", parent="g", kind=3, start=1_000_000, end=810_000_000, name="call alpha", trace_id=f"new{copy}"),
                _span("a", "alpha", parent="ga", start=2_000_000, end=808_000_000, name="GET /work", trace_id=f"new{copy}"),
                _span("ai", "alpha", parent="a", kind=1, start=3_000_000, end=803_000_000, name="injected_delay", trace_id=f"new{copy}"),
                _span("ab", "alpha", parent="a", kind=3, start=804_000_000, end=807_000_000, name="call beta", trace_id=f"new{copy}"),
                _span("b", "beta", parent="ab", start=805_000_000, end=806_500_000, name="GET /work", trace_id=f"new{copy}"),
            ]
        )
    result = _run(leftover + current, [_anomaly("gateway", "latency_ms", 11, 1), _anomaly("alpha", "latency_ms", 12, 2)])
    assert result["causes"][0]["node"] == "alpha"
    assert "beta" not in {item["node"] for item in result["causes"]}


def test_diagnosis_is_deterministic():
    spans = _slow_beta_spans()
    anomalies = [_anomaly("beta", "latency_ms"), _anomaly("gateway", "latency_ms", event_id=2)]
    first = _run(spans, anomalies)
    second = _run(spans, anomalies)
    assert first["causes"] == second["causes"]
    assert first["status"] == second["status"]


def test_healthy_traffic_is_not_an_incident():
    spans = [
        _span("g", "gateway", start=0, end=10_000_000, name="GET /work"),
        _span("b", "beta", parent="g", start=1_000_000, end=8_000_000, name="GET /work"),
        _span("bd", "beta", parent="b", kind=3, start=2_000_000, end=4_000_000, name="postgresql.query", attributes={"db.system": "postgresql", "peer.service": "refdb"}),
    ]
    result = _run(spans, [])
    assert result["status"] == "no_incident"
    assert result["causes"] == []


def test_diagnose_code_does_not_read_scenario_labels():
    text = Path(__file__).resolve().parents[1].joinpath("diagnose.py").read_text(encoding="utf-8")
    assert "scenarios" not in text
    assert "topology" not in text
    assert "must_not_rank" not in text
    assert "SERVICE_PEERS" not in text
