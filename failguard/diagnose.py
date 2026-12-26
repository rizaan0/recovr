"""Rank likely incident origins from anomalies, the dependency graph, and traces.

This module does not read scenario manifests or ground-truth labels.
A slow or early service is evidence, not a verdict.
"""

from __future__ import annotations

import time
from collections import defaultdict

from failguard.graph import build_graph
from failguard.trace_analysis import analyze

VERSION = "phase5.v1"
CLIENT = 3
SERVER = 2
LOCAL_SLOW_MS = 150.0
DB_SLOW_MS = 150.0
RECENT_SPAN_SECONDS = 60.0
LOCAL_SIGNALS = {
    "cpu_percent",
    "memory_rss_bytes",
    "memory_slope_bytes_per_s",
    "health",
    "error_rate",
}


class DiagnosisBook:
    def __init__(self, maxlen: int = 100) -> None:
        self._records: list[dict] = []
        self._maxlen = maxlen
        self._next_id = 1

    def add(self, diagnosis: dict) -> dict:
        record = dict(diagnosis)
        record["id"] = self._next_id
        self._next_id += 1
        self._records.append(record)
        if len(self._records) > self._maxlen:
            self._records = self._records[-self._maxlen :]
        return record

    def recent(self) -> list[dict]:
        return list(self._records)

    def latest(self) -> dict | None:
        return self._records[-1] if self._records else None


def investigate(
    *,
    anomalies: list[dict],
    open_anomalies: list[dict],
    spans: list[dict],
    graph: dict,
    health: dict[str, dict],
    coverage: dict[str, dict],
    now: float | None = None,
) -> dict:
    investigated_at = now if now is not None else time.time()
    open_events = list(open_anomalies)
    stats = _trace_stats(spans)
    nodes = {node["id"]: node for node in graph.get("nodes") or []}
    edges = [edge for edge in graph.get("edges") or [] if edge.get("status") == "observed"]
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    for edge in edges:
        outgoing[edge["source"]].append(edge["target"])
        incoming[edge["target"]].append(edge["source"])
    for source, targets in stats["attempted"].items():
        for target in targets:
            if target not in outgoing[source]:
                outgoing[source].append(target)

    involved = _involved(open_events, stats, health)
    candidates = _candidates(involved, outgoing, nodes, stats)
    judged = [
        _judge(name, nodes.get(name, {"id": name, "kind": "service"}), open_events, stats, health, coverage, outgoing, incoming)
        for name in sorted(candidates)
    ]
    causes = _select_causes(judged, outgoing)
    affected = _affected(involved, causes, stats, outgoing)
    status, confidence, reasons = _outcome(causes, judged, open_events, stats, involved)
    window = _window(open_events, spans, investigated_at)
    return {
        "algorithm_version": VERSION,
        "investigated_at": investigated_at,
        "window_start": window[0],
        "window_end": window[1],
        "status": status,
        "confidence": confidence,
        "reasons": reasons,
        "causes": causes,
        "candidates": judged,
        "affected_services": affected,
        "impact": _impact(causes, affected, stats),
        "involved_services": sorted(involved),
        "trace_count": stats["trace_count"],
        "incomplete_traces": stats["incomplete_traces"],
    }


def investigate_store(
    store,
    engine,
    declarations: list[tuple[str, str]] | None = None,
    open_anomalies: list[dict] | None = None,
) -> dict:
    now = time.time()
    if open_anomalies is None:
        open_anomalies = engine.state()["open"]
    starts = [event["start_time"] for event in open_anomalies if event.get("start_time") is not None]
    cutoff = (min(starts) - 20.0) if starts else (now - RECENT_SPAN_SECONDS)
    spans = [span for span in store.recent_spans() if _span_time(span) >= cutoff]
    graph = build_graph(spans, declarations).snapshot()
    names = set(engine.config["services"])
    names.update(node["id"] for node in graph["nodes"])
    names.update(store.services())
    health = {name: store.health_for(name) for name in sorted(names)}
    return investigate(
        anomalies=engine.recent(),
        open_anomalies=open_anomalies,
        spans=spans,
        graph=graph,
        health=health,
        coverage=engine.state()["coverage"],
        now=now,
    )


def _trace_stats(spans: list[dict]) -> dict:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for span in spans:
        if span.get("trace_id"):
            grouped[span["trace_id"]].append(span)
    services: dict[str, dict] = defaultdict(_service_bucket)
    databases: dict[str, dict] = defaultdict(lambda: {"clients": defaultdict(list)})
    attempted: dict[str, set[str]] = defaultdict(set)
    incomplete = 0
    for trace_id, trace_spans in grouped.items():
        analysis = analyze(trace_id, trace_spans)
        if analysis["status"] != "ok":
            incomplete += 1
        raw = {span.get("span_id"): span for span in trace_spans if span.get("span_id")}
        per_service: dict[str, dict] = {}
        for item in analysis.get("spans") or []:
            service = item.get("service")
            if not service:
                continue
            sample = per_service.setdefault(service, {"local_ms": 0.0, "wait_ms": 0.0, "duration_ms": 0.0, "error": False})
            source = raw.get(item["span_id"]) or {}
            attributes = source.get("attributes") or {}
            if item.get("error"):
                sample["error"] = True
            if int(item.get("kind") or 0) == CLIENT and not attributes.get("db.system"):
                peer = attributes.get("peer.service") or attributes.get("ref.peer")
                if peer:
                    attempted[service].add(str(peer))
            if int(item.get("kind") or 0) == CLIENT and attributes.get("db.system"):
                target = str(attributes.get("peer.service") or attributes.get("db.name") or attributes.get("db.system"))
                databases[target]["clients"][service].append(
                    {
                        "trace_id": trace_id,
                        "duration_ms": item["duration_ms"],
                        "error": bool(item.get("error") or _raw_error(source)),
                    }
                )
                continue
            sample["local_ms"] = max(sample["local_ms"], float(item.get("self_time_ms") or 0))
            if int(item.get("kind") or 0) == SERVER:
                sample["wait_ms"] = max(sample["wait_ms"], float(item.get("downstream_wait_ms") or 0))
                sample["duration_ms"] = max(sample["duration_ms"], float(item.get("duration_ms") or 0))
        for service, sample in per_service.items():
            bucket = services[service]
            bucket["local_samples"].append(sample["local_ms"])
            bucket["wait_samples"].append(sample["wait_ms"])
            bucket["duration_samples"].append(sample["duration_ms"])
            bucket["traces"] += 1
            if sample["error"]:
                bucket["error_traces"].append(trace_id)
    for bucket in services.values():
        bucket["local_ms"] = _percentile(bucket["local_samples"], 0.75)
        bucket["wait_ms"] = _percentile(bucket["wait_samples"], 0.75)
        bucket["duration_ms"] = _percentile(bucket["duration_samples"], 0.75)
        bucket["error"] = bucket["traces"] > 0 and len(bucket["error_traces"]) * 2 >= bucket["traces"]
    return {
        "trace_count": len(grouped),
        "incomplete_traces": incomplete,
        "services": services,
        "databases": databases,
        "attempted": attempted,
    }


def _service_bucket() -> dict:
    return {
        "local_ms": 0.0,
        "wait_ms": 0.0,
        "duration_ms": 0.0,
        "error": False,
        "error_traces": [],
        "local_samples": [],
        "wait_samples": [],
        "duration_samples": [],
        "traces": 0,
    }


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return ordered[index]


def _involved(open_events: list[dict], stats: dict, health: dict[str, dict]) -> set[str]:
    names = {event["service"] for event in open_events if event.get("service")}
    for service, bucket in stats["services"].items():
        if bucket["error"] or bucket["local_ms"] >= LOCAL_SLOW_MS or bucket["wait_ms"] >= LOCAL_SLOW_MS:
            names.add(service)
    for service, sample in health.items():
        if sample.get("status") == "down":
            names.add(service)
    for target, info in stats["databases"].items():
        if any(item["slow"] or item["error"] for item in _db_client_summaries(info)):
            names.add(target)
    return names


def _candidates(involved: set[str], outgoing: dict, nodes: dict, stats: dict) -> set[str]:
    names = set(involved)
    for source in list(involved):
        names.update(outgoing.get(source) or [])
    names.update(stats["databases"])
    names.update(name for name, node in nodes.items() if node.get("kind") == "database")
    return names


def _judge(name, node, open_events, stats, health, coverage, outgoing, incoming) -> dict:
    kind = node.get("kind") or "service"
    supporting: list[dict] = []
    contradicting: list[dict] = []
    missing: list[dict] = []
    events = [event for event in open_events if event.get("service") == name]
    local_events = [event for event in events if event.get("signal") in LOCAL_SIGNALS]
    wait_events = [event for event in events if event.get("signal") == "latency_ms"]
    service_stats = stats["services"].get(name) or _service_bucket()
    health_status = (health.get(name) or {}).get("status", "unknown")
    cover = (coverage.get(name) or {}).get("status", "unknown")

    if kind == "database":
        _judge_database(name, stats, supporting, contradicting, missing)
    else:
        if health_status == "down":
            supporting.append(_evidence("health", f"{name} health check is down", service=name))
        elif health_status in {"unknown", "stale"}:
            missing.append(_evidence("health", f"{name} health is {health_status}", service=name))
        for event in local_events:
            supporting.append(
                _evidence(
                    "anomaly",
                    event.get("reason") or f"{name} {event.get('signal')} anomaly",
                    service=name,
                    anomaly_id=event.get("id"),
                    signal=event.get("signal"),
                    onset=event.get("start_time"),
                )
            )
        if service_stats["local_ms"] >= LOCAL_SLOW_MS:
            supporting.append(
                _evidence(
                    "trace_self_time",
                    f"{name} local work reached {service_stats['local_ms']:.1f} ms",
                    service=name,
                    value_ms=round(service_stats["local_ms"], 3),
                )
            )
        if service_stats["error"] and not _callee_explains_error(name, stats, health, outgoing):
            supporting.append(_evidence("trace_error", f"{name} spans recorded an error", service=name))
        if wait_events and service_stats["wait_ms"] >= LOCAL_SLOW_MS and service_stats["local_ms"] < LOCAL_SLOW_MS:
            contradicting.append(
                _evidence(
                    "downstream_wait",
                    f"{name} latency is mostly waiting on a dependency ({service_stats['wait_ms']:.1f} ms)",
                    service=name,
                    value_ms=round(service_stats["wait_ms"], 3),
                )
            )
        if service_stats["error"] and _callee_explains_error(name, stats, health, outgoing):
            contradicting.append(
                _evidence("propagated_error", f"{name} errors match a failing dependency", service=name)
            )
        if not events and service_stats["traces"] == 0 and health_status != "down":
            missing.append(_evidence("telemetry", f"no anomaly or trace evidence for {name}", service=name))
        if stats["trace_count"] == 0:
            missing.append(_evidence("traces", "no traces were available", service=name))
        elif stats["incomplete_traces"]:
            missing.append(
                _evidence("traces", f"{stats['incomplete_traces']} traces were incomplete", service=name)
            )
        if cover in {"unknown", "warming"} and not local_events and health_status != "down":
            missing.append(_evidence("coverage", f"{name} coverage is {cover}", service=name))

    role = _role(kind, supporting, contradicting, service_stats, local_events, health_status)
    return {
        "node": name,
        "kind": kind,
        "role": role,
        "supporting": supporting,
        "contradicting": contradicting,
        "missing": missing,
        "local_ms": round(service_stats["local_ms"], 3) if kind != "database" else None,
        "wait_ms": round(service_stats["wait_ms"], 3) if kind != "database" else None,
        "anomaly_onset": min((event.get("start_time") for event in events if event.get("start_time") is not None), default=None),
    }


def _judge_database(name, stats, supporting, contradicting, missing) -> None:
    info = stats["databases"].get(name)
    if not info:
        missing.append(_evidence("traces", f"no database client spans named {name}"))
        return
    summaries = _db_client_summaries(info)
    slow_or_error = [item for item in summaries if item["slow"] or item["error"]]
    healthy = [item for item in summaries if not item["slow"] and not item["error"]]
    if len(slow_or_error) >= 2:
        clients = ", ".join(item["client"] for item in slow_or_error)
        supporting.append(
            _evidence(
                "shared_database",
                f"{clients} both show slow or failed calls to {name}",
                clients=[item["client"] for item in slow_or_error],
            )
        )
    elif len(slow_or_error) == 1 and healthy:
        contradicting.append(
            _evidence(
                "partial_database",
                f"only {slow_or_error[0]['client']} is slow or failing on {name}; another client is healthy",
                clients=[slow_or_error[0]["client"]],
            )
        )
    elif not slow_or_error:
        contradicting.append(_evidence("database_fast", f"client calls to {name} stayed fast and successful"))
    for item in summaries:
        if item["slow"]:
            supporting.append(
                _evidence(
                    "database_span",
                    f"{item['client']} waited {item['max_ms']:.1f} ms in calls to {name}",
                    service=item["client"],
                    value_ms=round(item["max_ms"], 3),
                )
            )


def _db_client_summaries(info: dict) -> list[dict]:
    summaries = []
    for client, samples in sorted(info["clients"].items()):
        if not samples:
            continue
        max_ms = _percentile([float(sample["duration_ms"]) for sample in samples], 0.75)
        error = sum(1 for sample in samples if sample["error"]) * 2 >= len(samples)
        summaries.append(
            {
                "client": client,
                "max_ms": max_ms,
                "slow": max_ms >= DB_SLOW_MS,
                "error": error,
                "samples": len(samples),
            }
        )
    return summaries


def _callee_explains_error(name, stats, health, outgoing) -> bool:
    for callee in outgoing.get(name) or []:
        if (health.get(callee) or {}).get("status") == "down":
            return True
        callee_stats = stats["services"].get(callee)
        if callee_stats and callee_stats["error"]:
            return True
        db = stats["databases"].get(callee)
        if db:
            summaries = _db_client_summaries(db)
            if summaries and all(item["error"] or item["slow"] for item in summaries):
                return True
    return False


def _role(kind, supporting, contradicting, service_stats, local_events, health_status) -> str:
    support_kinds = {item["kind"] for item in supporting}
    contra_kinds = {item["kind"] for item in contradicting}
    if kind == "database":
        if "shared_database" in support_kinds:
            return "cause"
        return "rejected"
    local = bool(local_events) or health_status == "down" or "trace_self_time" in support_kinds or "trace_error" in support_kinds
    if local and "downstream_wait" not in contra_kinds and "propagated_error" not in contra_kinds:
        return "cause"
    if "downstream_wait" in contra_kinds or "propagated_error" in contra_kinds:
        return "downstream"
    if local:
        return "cause"
    return "rejected"


def _select_causes(judged: list[dict], outgoing: dict) -> list[dict]:
    causes = [item for item in judged if item["role"] == "cause"]
    selected = []
    for item in causes:
        deeper = [
            other
            for other in causes
            if other["node"] != item["node"] and _reaches(item["node"], other["node"], outgoing)
        ]
        if deeper and item["kind"] != "database":
            # A caller with its own local signal can still be independent.
            independent = any(evidence["kind"] in {"anomaly", "health"} for evidence in item["supporting"])
            callee_local = any(
                evidence["kind"] in {"anomaly", "health", "trace_self_time", "trace_error", "shared_database"}
                for other in deeper
                for evidence in other["supporting"]
            )
            if callee_local and not independent:
                continue
            if callee_local and independent and not _independent_local(item):
                continue
        selected.append(item)
    selected.sort(key=lambda item: (_rank_key(item), item["node"]))
    ranked = []
    for index, item in enumerate(selected, start=1):
        ranked.append({**item, "rank": index, "confidence": _candidate_confidence(item)})
    return ranked


def _independent_local(item: dict) -> bool:
    for evidence in item["supporting"]:
        if evidence["kind"] == "health":
            return True
        if evidence["kind"] == "anomaly" and evidence.get("signal") != "error_rate":
            return True
    return False


def _rank_key(item: dict) -> tuple:
    kinds = {evidence["kind"] for evidence in item["supporting"]}
    if "shared_database" in kinds or "health" in kinds:
        return (0,)
    if "anomaly" in kinds:
        return (1,)
    if "trace_self_time" in kinds or "trace_error" in kinds:
        return (2,)
    return (3,)


def _candidate_confidence(item: dict) -> str:
    kinds = {evidence["kind"] for evidence in item["supporting"]}
    if item["missing"] and not kinds:
        return "low"
    if len(kinds) >= 2 and not item["contradicting"]:
        return "high"
    if kinds:
        return "medium"
    return "low"


def _affected(involved: set[str], causes: list[dict], stats: dict, outgoing: dict) -> list[str]:
    cause_names = {item["node"] for item in causes}
    affected = []
    for name in sorted(involved):
        if name in cause_names:
            continue
        if any(_reaches(name, cause, outgoing) for cause in cause_names):
            affected.append(name)
            continue
        bucket = stats["services"].get(name)
        if bucket and (bucket["error"] or bucket["wait_ms"] >= LOCAL_SLOW_MS or bucket["local_ms"] >= LOCAL_SLOW_MS):
            affected.append(name)
    return affected


def _outcome(causes, judged, open_events, stats, involved) -> tuple[str, str, list[str]]:
    reasons = []
    if not open_events and not involved:
        return "no_incident", "inconclusive", ["no anomalies or failing traces were observed"]
    if not causes:
        if stats["trace_count"] == 0:
            reasons.append("anomalies exist but traces are missing")
        elif stats["incomplete_traces"] and stats["incomplete_traces"] == stats["trace_count"]:
            reasons.append("all observed traces are incomplete")
        wait_only = judged and all(item["role"] != "cause" for item in judged)
        if wait_only:
            reasons.append("the available signals do not distinguish a local origin from a waiter")
        if not reasons:
            reasons.append("evidence is insufficient to name a cause")
        return "inconclusive", "inconclusive", reasons
    if len(causes) > 1:
        reasons.append("more than one independent candidate has local or shared-dependency evidence")
    confidence = "high" if all(item["confidence"] == "high" for item in causes) else "medium"
    if any(item["missing"] for item in causes):
        confidence = "medium" if confidence == "high" else confidence
    return "diagnosed", confidence, reasons


def _impact(causes, affected, stats) -> dict:
    gateway = stats["services"].get("gateway") or {}
    user_visible = "gateway" in affected or bool(gateway.get("error")) or float(gateway.get("wait_ms") or 0) >= LOCAL_SLOW_MS
    if not causes:
        summary = "No origin was selected."
    elif user_visible:
        summary = "The entry service shows wait or errors while the selected origin has local or shared-dependency evidence."
    else:
        summary = "The selected origin is abnormal; user-visible entry symptoms were not required."
    return {"user_visible": bool(user_visible and causes), "affected_count": len(affected), "summary": summary}


def _window(open_events, spans, now: float) -> tuple[float, float]:
    starts = [event["start_time"] for event in open_events if event.get("start_time") is not None]
    span_times = [
        int(span["start_time_unix_nano"]) / 1_000_000_000
        for span in spans
        if span.get("start_time_unix_nano")
    ]
    start = min(starts + span_times) if starts or span_times else now
    return start, now


def _reaches(source: str, target: str, outgoing: dict) -> bool:
    if source == target:
        return True
    seen = set()
    stack = list(outgoing.get(source) or [])
    while stack:
        current = stack.pop()
        if current == target:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(outgoing.get(current) or [])
    return False


def _evidence(kind: str, detail: str, **extra) -> dict:
    item = {"kind": kind, "detail": detail}
    item.update(extra)
    return item


def _span_time(span: dict) -> float:
    start = span.get("start_time_unix_nano")
    if start:
        return int(start) / 1_000_000_000
    return float(span.get("ingestion_time") or 0)


def _raw_error(span: dict) -> bool:
    if int(span.get("status_code") or 0) == 2:
        return True
    attributes = span.get("attributes") or {}
    if attributes.get("error") is True:
        return True
    status = attributes.get("http.status_code")
    return isinstance(status, int) and status >= 500
