"""In-memory stand-in for detector unit tests."""

from __future__ import annotations

import time


class FakeStore:
    def __init__(self) -> None:
        self.resources: dict[str, dict] = {}
        self.health: dict[str, dict] = {}
        self.metrics: dict[tuple[str, str], dict] = {}
        self.metric_hist: dict[tuple[str, str], list[dict]] = {}
        self.resource_hist: dict[str, list[dict]] = {}
        self.health_hist: dict[str, list[dict]] = {}

    def resource(self, service: str) -> dict:
        return self.resources.get(
            service,
            {"service": service, "status": "unknown", "cpu_percent": None, "memory_rss_bytes": None},
        )

    def health_for(self, service: str) -> dict:
        return self.health.get(service, {"service": service, "status": "unknown"})

    def metric(self, service: str, name: str) -> dict:
        return self.metrics.get((service, name), {"service": service, "name": name, "status": "unknown", "value": None})

    def metric_points(self, service: str, name: str) -> list[dict]:
        return list(self.metric_hist.get((service, name), []))

    def resource_points(self, service: str) -> list[dict]:
        return list(self.resource_hist.get(service, []))

    def health_points(self, service: str) -> list[dict]:
        return list(self.health_hist.get(service, []))

    def set_service(
        self,
        service: str,
        *,
        cpu: float | None = 5.0,
        memory: float | None = 40_000_000,
        slope: float | None = 0.0,
        health: str = "up",
        requests: int = 10,
        errors: int | None = 0,
        latency_sum: float = 200.0,
        latency_count: int = 10,
        resource_status: str = "ok",
        metric_status: str = "ok",
    ) -> None:
        now = time.time()
        resource = {
            "service": service,
            "status": resource_status,
            "cpu_percent": cpu,
            "memory_rss_bytes": memory,
            "memory_slope_bytes_per_s": slope,
            "ingestion_time": now,
        }
        self.resources[service] = resource
        self.resource_hist.setdefault(service, []).append(resource)
        health_sample = {"service": service, "status": health, "ingestion_time": now}
        self.health[service] = health_sample
        self.health_hist.setdefault(service, []).append(health_sample)
        self._metric(service, "http.server.request.count", {"value": requests, "status": metric_status})
        if errors is None:
            self.metrics.pop((service, "http.server.error.count"), None)
        else:
            self._metric(service, "http.server.error.count", {"value": errors, "status": metric_status})
        self._metric(
            service,
            "http.server.request.duration",
            {"count": latency_count, "sum": latency_sum, "status": metric_status, "kind": "histogram"},
        )

    def _metric(self, service: str, name: str, point: dict) -> None:
        payload = {"service": service, "name": name, "ingestion_time": time.time(), **point}
        self.metrics[(service, name)] = payload
        self.metric_hist.setdefault((service, name), []).append(payload)
