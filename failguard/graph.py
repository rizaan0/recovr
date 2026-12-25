"""Time-aware dependency graph learned from traces.

Edges are created from observed parent/child spans or database client spans.
A configured declaration stays unverified until a trace confirms it.
"""

from __future__ import annotations

import time
from pathlib import Path

import yaml

CLIENT = 3
SERVER = 2
CONFIG_PATH = Path(__file__).with_name("dependencies.yaml")


class DependencyGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple[str, str], dict] = {}
        self.history: list[dict] = []

    def declare(self, source: str, target: str, observed_at: float | None = None) -> None:
        self._touch_node(source, "service", observed_at)
        self._touch_node(target, "service", observed_at)
        edge = self._edge(source, target)
        if "configured" not in edge["provenance"]:
            edge["provenance"].append("configured")
        if edge["status"] != "observed":
            edge["status"] = "unverified"
        self._record("declared", source, target, observed_at or time.time())

    def observe_spans(self, spans: list[dict]) -> None:
        by_id = {span.get("span_id"): span for span in spans if span.get("span_id")}
        for span in spans:
            if not _valid_span(span):
                continue
            service = span.get("service")
            if not service:
                continue
            seen_at = _event_time(span)
            self._touch_node(service, "service", seen_at)
            parent = by_id.get(span.get("parent_span_id") or "")
            if parent and parent.get("service") and parent.get("service") != service:
                self._observe_edge(parent["service"], service, "service", span, seen_at)
            dependency = _client_dependency(span)
            if dependency and dependency[1] == "database":
                target, kind = dependency
                self._observe_edge(service, target, kind, span, seen_at)
            elif dependency and dependency[1] == "service" and not _has_child_on(spans, span, dependency[0]):
                # A named peer without a matching callee span is incomplete evidence.
                # It does not create an observed service edge.
                continue

    def snapshot(self, at_time: float | None = None) -> dict:
        cutoff = at_time if at_time is not None else time.time()
        nodes = [
            node
            for node in self.nodes.values()
            if node["first_seen"] is None or node["first_seen"] <= cutoff
        ]
        edges = []
        for edge in self.edges.values():
            first = edge["first_seen"]
            if first is not None and first > cutoff:
                continue
            if edge["status"] == "unverified" and edge.get("declared_at", 0) > cutoff:
                continue
            edges.append(_public_edge(edge, cutoff))
        return {
            "at_time": cutoff,
            "nodes": sorted(nodes, key=lambda item: item["id"]),
            "edges": sorted(edges, key=lambda item: (item["source"], item["target"])),
        }

    def _observe_edge(self, source: str, target: str, target_kind: str, span: dict, seen_at: float) -> None:
        self._touch_node(source, "service", seen_at)
        self._touch_node(target, target_kind, seen_at)
        edge = self._edge(source, target)
        first = edge["first_seen"] is None
        edge["status"] = "observed"
        if "trace" not in edge["provenance"]:
            edge["provenance"].append("trace")
        edge["call_count"] += 1
        if _span_error(span):
            edge["error_count"] += 1
        duration = span.get("duration_ms")
        if duration is not None:
            edge["latency_ms_sum"] += float(duration)
            edge["latency_samples"] += 1
        edge["first_seen"] = seen_at if edge["first_seen"] is None else min(edge["first_seen"], seen_at)
        edge["last_seen"] = seen_at if edge["last_seen"] is None else max(edge["last_seen"], seen_at)
        if first:
            self._record("observed", source, target, seen_at)

    def _edge(self, source: str, target: str) -> dict:
        key = (source, target)
        if key not in self.edges:
            self.edges[key] = {
                "source": source,
                "target": target,
                "status": "unverified",
                "provenance": [],
                "call_count": 0,
                "error_count": 0,
                "latency_ms_sum": 0.0,
                "latency_samples": 0,
                "first_seen": None,
                "last_seen": None,
                "declared_at": time.time(),
            }
        return self.edges[key]

    def _touch_node(self, node_id: str, kind: str, seen_at: float | None) -> None:
        node = self.nodes.get(node_id)
        if node is None:
            self.nodes[node_id] = {
                "id": node_id,
                "kind": kind,
                "first_seen": seen_at,
                "last_seen": seen_at,
            }
            return
        if kind == "database":
            node["kind"] = "database"
        if seen_at is None:
            return
        node["first_seen"] = seen_at if node["first_seen"] is None else min(node["first_seen"], seen_at)
        node["last_seen"] = seen_at if node["last_seen"] is None else max(node["last_seen"], seen_at)

    def _record(self, event: str, source: str, target: str, at_time: float) -> None:
        self.history.append(
            {"event": event, "source": source, "target": target, "at_time": at_time}
        )


def build_graph(spans: list[dict], declarations: list[tuple[str, str]] | None = None) -> DependencyGraph:
    graph = DependencyGraph()
    for source, target in declarations or []:
        graph.declare(source, target)
    grouped: dict[str, list[dict]] = {}
    for span in spans:
        trace_id = span.get("trace_id")
        if trace_id:
            grouped.setdefault(trace_id, []).append(span)
    for trace_spans in grouped.values():
        graph.observe_spans(trace_spans)
    return graph


def load_declarations(path: Path | None = None) -> list[tuple[str, str]]:
    payload = yaml.safe_load((path or CONFIG_PATH).read_text(encoding="utf-8")) or {}
    declarations = []
    for item in payload.get("declarations") or []:
        source = item.get("source")
        target = item.get("target")
        if source and target:
            declarations.append((str(source), str(target)))
    return declarations


def _public_edge(edge: dict, cutoff: float) -> dict:
    samples = edge["latency_samples"]
    return {
        "source": edge["source"],
        "target": edge["target"],
        "status": edge["status"],
        "provenance": list(edge["provenance"]),
        "call_count": edge["call_count"],
        "error_count": edge["error_count"],
        "latency_ms_avg": (edge["latency_ms_sum"] / samples) if samples else None,
        "first_seen": edge["first_seen"],
        "last_seen": edge["last_seen"] if edge["last_seen"] is None or edge["last_seen"] <= cutoff else cutoff,
    }


def _client_dependency(span: dict) -> tuple[str, str] | None:
    if int(span.get("kind") or 0) != CLIENT:
        return None
    attributes = span.get("attributes") or {}
    if attributes.get("db.system"):
        name = attributes.get("peer.service") or attributes.get("db.name") or attributes.get("db.system")
        return str(name), "database"
    peer = attributes.get("peer.service") or attributes.get("ref.peer")
    if peer:
        return str(peer), "service"
    return None


def _has_child_on(spans: list[dict], parent: dict, service: str) -> bool:
    parent_id = parent.get("span_id")
    return any(
        span.get("parent_span_id") == parent_id and span.get("service") == service
        for span in spans
    )


def _valid_span(span: dict) -> bool:
    if not span.get("trace_id") or not span.get("span_id"):
        return False
    start = span.get("start_time_unix_nano")
    end = span.get("end_time_unix_nano")
    if start is None or end is None:
        return False
    return int(end) >= int(start)


def _event_time(span: dict) -> float:
    start = span.get("start_time_unix_nano")
    if start:
        return int(start) / 1_000_000_000
    return float(span.get("ingestion_time") or time.time())


def _span_error(span: dict) -> bool:
    if int(span.get("status_code") or 0) == 2:
        return True
    attributes = span.get("attributes") or {}
    if attributes.get("error") is True:
        return True
    status = attributes.get("http.status_code")
    return isinstance(status, int) and status >= 500
