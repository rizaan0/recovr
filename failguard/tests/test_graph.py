from failguard.graph import DependencyGraph, build_graph
from failguard.trace_analysis import analyze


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
) -> dict:
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent,
        "service": service,
        "name": name,
        "kind": kind,
        "status_code": 0,
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
        "duration_ms": (end - start) / 1_000_000,
        "attributes": attributes or {},
        "ingestion_time": start / 1_000_000_000,
    }


def test_cross_service_parent_creates_observed_edge():
    spans = [
        _span("a", "gateway", kind=2, start=0, end=10_000_000),
        _span("b", "gateway", parent="a", kind=3, start=1_000_000, end=9_000_000, attributes={"ref.peer": "alpha"}),
        _span("c", "alpha", parent="b", kind=2, start=2_000_000, end=8_000_000),
    ]
    graph = build_graph(spans).snapshot()
    edges = {(edge["source"], edge["target"]): edge for edge in graph["edges"]}
    assert edges[("gateway", "alpha")]["status"] == "observed"
    assert "trace" in edges[("gateway", "alpha")]["provenance"]


def test_missing_callee_span_does_not_create_service_edge():
    spans = [
        _span("a", "gateway", kind=2),
        _span("b", "gateway", parent="a", kind=3, attributes={"ref.peer": "alpha"}),
    ]
    graph = build_graph(spans).snapshot()
    assert graph["edges"] == []


def test_database_edge_uses_span_peer_name():
    spans = [
        _span(
            "db",
            "beta",
            kind=3,
            attributes={"db.system": "postgresql", "peer.service": "refdb"},
        )
    ]
    graph = build_graph(spans).snapshot()
    edge = graph["edges"][0]
    assert edge["source"] == "beta"
    assert edge["target"] == "refdb"
    assert edge["status"] == "observed"
    node = next(item for item in graph["nodes"] if item["id"] == "refdb")
    assert node["kind"] == "database"


def test_configured_edge_stays_unverified_until_observed():
    graph = DependencyGraph()
    graph.declare("gateway", "payments")
    snapshot = graph.snapshot()
    edge = snapshot["edges"][0]
    assert edge["status"] == "unverified"
    assert edge["provenance"] == ["configured"]
    graph.observe_spans(
        [
            _span("a", "gateway", kind=3),
            _span("b", "payments", parent="a", kind=2),
        ]
    )
    confirmed = graph.snapshot()["edges"][0]
    assert confirmed["status"] == "observed"
    assert set(confirmed["provenance"]) == {"configured", "trace"}


def test_graph_snapshot_hides_later_edges():
    spans = [
        _span("a", "gateway", kind=3, start=5_000_000_000, end=6_000_000_000),
        _span("b", "alpha", parent="a", kind=2, start=5_100_000_000, end=5_900_000_000),
    ]
    graph = build_graph(spans)
    early = graph.snapshot(at_time=1.0)
    later = graph.snapshot(at_time=10.0)
    assert early["edges"] == []
    assert later["edges"][0]["target"] == "alpha"


def test_parallel_downstream_wait_uses_union_not_sum():
    spans = [
        _span("root", "gateway", kind=2, start=0, end=10_000_000),
        _span("left", "alpha", parent="root", kind=2, start=1_000_000, end=8_000_000),
        _span("right", "gamma", parent="root", kind=2, start=2_000_000, end=9_000_000),
    ]
    result = analyze("t1", spans)
    root = next(item for item in result["spans"] if item["span_id"] == "root")
    assert root["duration_ms"] == 10.0
    assert root["downstream_wait_ms"] == 8.0
    assert root["self_time_ms"] == 2.0
    assert result["critical_path"][0]["service"] == "gateway"


def test_malformed_and_missing_parent_are_incomplete():
    spans = [
        _span("bad", "gateway", start=5_000_000, end=1_000_000),
        _span("child", "alpha", parent="missing", kind=2),
    ]
    result = analyze("t1", spans)
    assert result["status"] == "incomplete"
    assert result["rejected"]
    assert "child" in result["missing_parent_span_ids"]


def test_graph_code_does_not_import_fixture_topology():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = (root / "graph.py").read_text(encoding="utf-8") + (root / "trace_analysis.py").read_text(encoding="utf-8")
    assert "SERVICE_PEERS" not in text
    assert "topology" not in text
    assert "scenarios" not in text
    assert "must_not_rank" not in text
