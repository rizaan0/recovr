"""Bounded in-memory telemetry store for the Phase 2 prototype.

This is not the product metrics-store decision. Missing samples stay unknown.
They are not stored or returned as zero.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class TelemetryStore:
    def __init__(self, stale_after_s: float = 15, max_spans: int = 4000, max_samples: int = 120) -> None:
        self.stale_after_s = stale_after_s
        self._lock = threading.Lock()
        self.spans: deque[dict] = deque(maxlen=max_spans)
        self.metrics: dict[tuple[str, str], dict] = {}
        self.metric_history: dict[tuple[str, str], deque[dict]] = defaultdict(lambda: deque(maxlen=max_samples))
        self.resources: dict[str, deque[dict]] = defaultdict(lambda: deque(maxlen=max_samples))
        self.health: dict[str, dict] = {}
        self.health_history: dict[str, deque[dict]] = defaultdict(lambda: deque(maxlen=max_samples))
        self.events: deque[dict] = deque(maxlen=500)
        self.container_ids: dict[str, str] = {}

    def add_spans(self, spans: list[dict]) -> None:
        with self._lock:
            self.spans.extend(spans)

    def add_metric(self, point: dict) -> None:
        key = (point["service"], point["name"])
        with self._lock:
            self.metrics[key] = point
            self.metric_history[key].append(point)

    def add_resource(self, sample: dict) -> None:
        service = sample["service"]
        with self._lock:
            previous = self.container_ids.get(service)
            container_id = sample.get("container_id")
            if previous and container_id and previous != container_id:
                self.events.append(
                    {
                        "type": "container_recreated",
                        "service": service,
                        "previous_container_id": previous,
                        "container_id": container_id,
                        "ingestion_time": time.time(),
                    }
                )
            if container_id:
                self.container_ids[service] = container_id
            history = self.resources[service]
            if history:
                prior = history[-1]
                dt = sample["ingestion_time"] - prior["ingestion_time"]
                if dt > 0 and sample.get("memory_rss_bytes") is not None and prior.get("memory_rss_bytes") is not None:
                    sample["memory_slope_bytes_per_s"] = (
                        sample["memory_rss_bytes"] - prior["memory_rss_bytes"]
                    ) / dt
                else:
                    sample["memory_slope_bytes_per_s"] = None
            else:
                sample["memory_slope_bytes_per_s"] = None
            history.append(sample)

    def mark_resource_missing(self, service: str) -> None:
        with self._lock:
            self.resources[service].append(
                {
                    "service": service,
                    "status": "unknown",
                    "container_id": None,
                    "cpu_percent": None,
                    "memory_rss_bytes": None,
                    "memory_slope_bytes_per_s": None,
                    "network_rx_bytes": None,
                    "network_tx_bytes": None,
                    "sockets": None,
                    "ingestion_time": time.time(),
                }
            )

    def add_health(self, sample: dict) -> None:
        with self._lock:
            self.health[sample["service"]] = sample
            self.health_history[sample["service"]].append(sample)

    def metric_points(self, service: str, name: str) -> list[dict]:
        with self._lock:
            return list(self.metric_history.get((service, name), ()))

    def resource_points(self, service: str) -> list[dict]:
        with self._lock:
            return list(self.resources.get(service, ()))

    def health_points(self, service: str) -> list[dict]:
        with self._lock:
            return list(self.health_history.get(service, ()))

    def spans_for(self, trace_id: str) -> list[dict]:
        with self._lock:
            return [span for span in self.spans if span["trace_id"] == trace_id]

    def recent_spans(self) -> list[dict]:
        with self._lock:
            return list(self.spans)

    def trace_ids(self) -> list[str]:
        with self._lock:
            seen: list[str] = []
            for span in self.spans:
                trace_id = span.get("trace_id")
                if trace_id and trace_id not in seen:
                    seen.append(trace_id)
            return seen

    def metric(self, service: str, name: str) -> dict:
        with self._lock:
            point = self.metrics.get((service, name))
        if point is None:
            return {"service": service, "name": name, "status": "unknown", "value": None}
        age = time.time() - point["ingestion_time"]
        status = "stale" if age > self.stale_after_s else "ok"
        return {**point, "status": status}

    def resource(self, service: str) -> dict:
        with self._lock:
            history = self.resources.get(service)
            sample = history[-1] if history else None
        if sample is None:
            return {"service": service, "status": "unknown", "cpu_percent": None, "memory_rss_bytes": None}
        age = time.time() - sample["ingestion_time"]
        status = sample.get("status", "ok")
        if status == "ok" and age > self.stale_after_s:
            status = "stale"
        return {**sample, "status": status}

    def health_for(self, service: str) -> dict:
        with self._lock:
            sample = self.health.get(service)
        if sample is None:
            return {"service": service, "status": "unknown"}
        age = time.time() - sample["ingestion_time"]
        status = sample["status"]
        if age > self.stale_after_s:
            status = "stale"
        return {**sample, "status": status}

    def services(self) -> list[str]:
        with self._lock:
            names = set(self.container_ids)
            names.update(service for service, _name in self.metrics)
            names.update(span["service"] for span in self.spans if span.get("service"))
            names.update(self.health)
        return sorted(names)

    def recent_events(self) -> list[dict]:
        with self._lock:
            return list(self.events)
