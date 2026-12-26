"""Group anomalies into incidents and track acknowledgement and recovery.

Missing telemetry does not resolve an incident. Diagnosis is requested from
Phase 5; this module does not rank causes itself.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

from failguard.diagnose import investigate_store
from failguard.features import snapshot
from failguard.graph import build_graph

LOCAL_SIGNALS = {
    "health",
    "cpu_percent",
    "memory_rss_bytes",
    "memory_slope_bytes_per_s",
    "error_rate",
}
RESOURCE_SIGNALS = {
    "health",
    "cpu_percent",
    "memory_rss_bytes",
    "memory_slope_bytes_per_s",
}
REOPEN_COOLDOWN_S = 120.0
RECOVERY_HOLD_S = 6.0


class IncidentBook:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._incidents: dict[int, dict] = {}
        self._next_id = 1

    def list(self) -> list[dict]:
        with self._lock:
            return [self._public(item) for item in sorted(self._incidents.values(), key=lambda row: row["id"], reverse=True)]

    def get(self, incident_id: int) -> dict | None:
        with self._lock:
            item = self._incidents.get(incident_id)
            return None if item is None else self._public(item)

    def acknowledge(self, incident_id: int, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        with self._lock:
            item = self._incidents.get(incident_id)
            if item is None:
                return None
            if item["status"] == "resolved":
                return self._public(item)
            item["acknowledged_at"] = now
            if item["status"] in {"open", "reopened"}:
                item["status"] = "acknowledged"
            item["updated_at"] = now
            self._event(item, now, "acknowledged", "incident acknowledged")
            return self._public(item)

    def resolve(self, incident_id: int, now: float | None = None, automatic: bool = False) -> dict | None:
        now = time.time() if now is None else now
        with self._lock:
            item = self._incidents.get(incident_id)
            if item is None:
                return None
            item["status"] = "resolved"
            item["resolved_at"] = now
            item["updated_at"] = now
            item["recovery_started_at"] = None
            detail = "resolved from recovered monitoring" if automatic else "resolved manually"
            self._event(item, now, "resolved", detail)
            return self._public(item)

    def sync(self, store, engine, declarations: list[tuple[str, str]] | None = None, now: float | None = None) -> None:
        now = time.time() if now is None else now
        graph = build_graph(store.recent_spans(), declarations).snapshot()
        open_anomalies = engine.state()["open"]
        coverage = engine.state()["coverage"]
        groups = group_anomalies(open_anomalies, graph)
        with self._lock:
            self._apply_groups(groups, open_anomalies, now)
            self._update_recovery(store, engine, coverage, now)
            pending = [
                item["id"]
                for item in self._incidents.values()
                if item["status"] != "resolved" and item.get("needs_diagnosis")
            ]
        for incident_id in pending:
            self._diagnose(incident_id, store, engine, declarations, now)

    def _apply_groups(self, groups: list[list[dict]], open_anomalies: list[dict], now: float) -> None:
        open_ids = {event["id"] for event in open_anomalies}
        claimed_incidents: set[int] = set()
        for group in groups:
            fingerprint = _fingerprint(group)
            match = self._match(group, fingerprint, now, claimed_incidents)
            if match is None:
                match = self._create(group, fingerprint, now)
            else:
                self._refresh(match, group, fingerprint, now)
            claimed_incidents.add(match["id"])
            match["open_anomaly_ids"] = [event["id"] for event in group]
        for item in self._incidents.values():
            if item["status"] == "resolved":
                continue
            still_open = [anomaly_id for anomaly_id in item["anomaly_ids"] if anomaly_id in open_ids]
            if still_open:
                item["open_anomaly_ids"] = still_open
                continue
            if item["status"] != "recovering":
                item["status"] = "recovering"
                item["recovery_started_at"] = now
                item["updated_at"] = now
                item["open_anomaly_ids"] = []
                self._event(item, now, "recovering", "member anomalies ended; waiting for monitoring verification")

    def _match(self, group: list[dict], fingerprint: str, now: float, claimed: set[int]) -> dict | None:
        group_ids = {event["id"] for event in group}
        group_services = {event["service"] for event in group}
        for item in self._incidents.values():
            if item["status"] == "resolved" or item["id"] in claimed:
                continue
            if group_ids & set(item["anomaly_ids"]) or group_services & set(item["services"]):
                return item
        for item in self._incidents.values():
            if item["status"] != "resolved":
                continue
            if item["fingerprint"] == fingerprint and item.get("resolved_at") and now - item["resolved_at"] <= REOPEN_COOLDOWN_S:
                item["status"] = "reopened"
                item["resolved_at"] = None
                item["updated_at"] = now
                item["needs_diagnosis"] = True
                self._event(item, now, "reopened", "same anomaly group returned within the cooldown")
                return item
        return None

    def _create(self, group: list[dict], fingerprint: str, now: float) -> dict:
        item = {
            "id": self._next_id,
            "status": "open",
            "fingerprint": fingerprint,
            "created_at": now,
            "updated_at": now,
            "acknowledged_at": None,
            "resolved_at": None,
            "recovery_started_at": None,
            "anomaly_ids": [event["id"] for event in group],
            "open_anomaly_ids": [event["id"] for event in group],
            "services": sorted({event["service"] for event in group}),
            "anomalies": [_brief_anomaly(event) for event in group],
            "diagnosis": None,
            "needs_diagnosis": True,
            "timeline": [],
        }
        self._next_id += 1
        self._incidents[item["id"]] = item
        self._event(item, now, "created", "incident created from grouped anomalies")
        return item

    def _refresh(self, item: dict, group: list[dict], fingerprint: str, now: float) -> None:
        known = set(item["anomaly_ids"])
        added = [event for event in group if event["id"] not in known]
        if added:
            item["anomaly_ids"].extend(event["id"] for event in added)
            item["anomalies"].extend(_brief_anomaly(event) for event in added)
            item["services"] = sorted(set(item["services"]) | {event["service"] for event in added})
            item["needs_diagnosis"] = True
            self._event(item, now, "updated", "related anomalies joined the incident")
        if item["status"] == "recovering":
            item["status"] = "acknowledged" if item.get("acknowledged_at") else "open"
            item["recovery_started_at"] = None
            item["needs_diagnosis"] = True
            self._event(item, now, "updated", "anomalies returned before recovery completed")
        item["fingerprint"] = fingerprint
        item["updated_at"] = now

    def _update_recovery(self, store, engine, coverage: dict, now: float) -> None:
        for item in self._incidents.values():
            if item["status"] != "recovering":
                continue
            blocked = _recovery_blocked(item, store, engine, coverage)
            if blocked:
                item["recovery_started_at"] = now
                self._event(item, now, "recovery_blocked", blocked)
                continue
            started = item.get("recovery_started_at") or now
            if now - started >= RECOVERY_HOLD_S:
                item["status"] = "resolved"
                item["resolved_at"] = now
                item["updated_at"] = now
                item["recovery_started_at"] = None
                self._event(item, now, "resolved", "resolved from recovered monitoring")

    def _diagnose(self, incident_id: int, store, engine, declarations, now: float) -> None:
        with self._lock:
            item = self._incidents.get(incident_id)
            if item is None:
                return
            open_ids = set(item.get("open_anomaly_ids") or [])
            subset = [event for event in engine.state()["open"] if event["id"] in open_ids]
        diagnosis = investigate_store(store, engine, declarations, open_anomalies=subset)
        diagnosis = dict(diagnosis)
        with self._lock:
            item = self._incidents.get(incident_id)
            if item is None:
                return
            item["diagnosis"] = diagnosis
            item["needs_diagnosis"] = False
            item["updated_at"] = now
            status = diagnosis.get("status")
            self._event(item, now, "diagnosed", f"diagnosis status {status}")

    def _event(self, item: dict, now: float, kind: str, detail: str) -> None:
        timeline = item["timeline"]
        if timeline and timeline[-1]["kind"] == kind and timeline[-1]["detail"] == detail:
            return
        timeline.append({"at": now, "kind": kind, "detail": detail})

    def _public(self, item: dict) -> dict:
        return {
            "id": item["id"],
            "status": item["status"],
            "fingerprint": item["fingerprint"],
            "created_at": item["created_at"],
            "updated_at": item["updated_at"],
            "acknowledged_at": item["acknowledged_at"],
            "resolved_at": item["resolved_at"],
            "anomaly_ids": list(item["anomaly_ids"]),
            "open_anomaly_ids": list(item.get("open_anomaly_ids") or []),
            "services": list(item["services"]),
            "anomalies": list(item["anomalies"]),
            "diagnosis": item["diagnosis"],
            "timeline": list(item["timeline"]),
        }


def group_anomalies(anomalies: list[dict], graph: dict) -> list[list[dict]]:
    if not anomalies:
        return []
    outgoing, incoming = _edges(graph)
    db_clients = _database_clients(graph)
    parent = {event["id"]: event["id"] for event in anomalies}

    def find(event_id: int) -> int:
        while parent[event_id] != event_id:
            parent[event_id] = parent[parent[event_id]]
            event_id = parent[event_id]
        return event_id

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    by_service: dict[str, list[dict]] = defaultdict(list)
    for event in anomalies:
        by_service[event["service"]].append(event)

    seeds = [event for event in anomalies if event.get("signal") in LOCAL_SIGNALS]
    for seed in seeds:
        for other in by_service[seed["service"]]:
            union(seed["id"], other["id"])
        caller_signals = {"latency_ms", "multivariate"}
        if seed.get("signal") not in RESOURCE_SIGNALS:
            caller_signals.update({"error_rate"})
        for caller in _callers(seed["service"], incoming):
            for event in by_service.get(caller, []):
                if event.get("signal") in caller_signals:
                    union(seed["id"], event["id"])

    latency_only = [
        event
        for event in anomalies
        if event.get("signal") in {"latency_ms", "multivariate"}
        and not any(item.get("signal") in LOCAL_SIGNALS for item in by_service[event["service"]])
    ]
    for event in latency_only:
        for other in latency_only:
            if event["id"] >= other["id"]:
                continue
            if _related_path(event["service"], other["service"], outgoing):
                union(event["id"], other["id"])

    _merge_shared_database(anomalies, by_service, db_clients, incoming, union)

    grouped: dict[int, list[dict]] = defaultdict(list)
    for event in anomalies:
        grouped[find(event["id"])].append(event)
    return [sorted(group, key=lambda item: item["id"]) for group in grouped.values()]


def _merge_shared_database(anomalies, by_service, db_clients, incoming, union) -> None:
    for clients in db_clients.values():
        involved = []
        for service in clients:
            events = by_service.get(service) or []
            signals = {event.get("signal") for event in events}
            if signals & RESOURCE_SIGNALS:
                continue
            if signals & {"latency_ms", "error_rate", "multivariate"}:
                involved.extend(events)
        client_services = {event["service"] for event in involved}
        if len(client_services) >= 2:
            first = involved[0]["id"]
            for event in involved[1:]:
                union(first, event["id"])
            callers = set()
            for service in client_services:
                callers.update(_callers(service, incoming))
            for event in anomalies:
                if event["service"] in callers and event.get("signal") in {"latency_ms", "error_rate", "multivariate"}:
                    union(first, event["id"])


def _recovery_blocked(item: dict, store, engine, coverage: dict) -> str | None:
    for service in item["services"]:
        cover = coverage.get(service) or {}
        if cover.get("telemetry") in {"unknown", "stale"} or cover.get("status") == "unknown":
            return f"{service} telemetry is unknown"
        health = store.health_for(service)
        if health.get("status") == "down":
            return f"{service} health is down"
        if health.get("status") in {"unknown", "stale"} and health.get("check") == "http":
            return f"{service} health is {health.get('status')}"
        resource = store.resource(service)
        if resource.get("status") in {"unknown", "stale"}:
            return f"{service} resources are {resource.get('status')}"
        features = snapshot(store, service, engine.config)
        signals = {anomaly["signal"] for anomaly in item["anomalies"] if anomaly["service"] == service}
        if "latency_ms" in signals and features.get("latency_ms") is None:
            return f"{service} latency is unknown"
        if "error_rate" in signals and features.get("error_rate") is None:
            return f"{service} error rate is unknown"
    return None


def _edges(graph: dict) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    for edge in graph.get("edges") or []:
        if edge.get("status") != "observed":
            continue
        outgoing[edge["source"]].append(edge["target"])
        incoming[edge["target"]].append(edge["source"])
    return outgoing, incoming


def _database_clients(graph: dict) -> dict[str, set[str]]:
    kinds = {node["id"]: node.get("kind") for node in graph.get("nodes") or []}
    clients: dict[str, set[str]] = defaultdict(set)
    for edge in graph.get("edges") or []:
        if edge.get("status") == "observed" and kinds.get(edge["target"]) == "database":
            clients[edge["target"]].add(edge["source"])
    return clients


def _callers(service: str, incoming: dict[str, list[str]]) -> set[str]:
    found = set()
    stack = list(incoming.get(service) or [])
    while stack:
        current = stack.pop()
        if current in found:
            continue
        found.add(current)
        stack.extend(incoming.get(current) or [])
    return found


def _related_path(left: str, right: str, outgoing: dict[str, list[str]]) -> bool:
    return _reaches(left, right, outgoing) or _reaches(right, left, outgoing)


def _reaches(source: str, target: str, outgoing: dict[str, list[str]]) -> bool:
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


def _fingerprint(group: list[dict]) -> str:
    pairs = sorted({(event["service"], event["signal"]) for event in group})
    return "|".join(f"{service}:{signal}" for service, signal in pairs)


def _brief_anomaly(event: dict) -> dict:
    return {
        "id": event["id"],
        "service": event["service"],
        "signal": event["signal"],
        "reason": event.get("reason"),
        "start_time": event.get("start_time"),
        "end_time": event.get("end_time"),
    }
