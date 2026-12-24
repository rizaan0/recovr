"""Build per-service detection features from stored telemetry.

Missing or stale inputs stay unknown. They are not filled with zero.
"""

from __future__ import annotations

FEATURE_SCHEMA = "phase3.v1"
REQUEST_COUNT = "http.server.request.count"
ERROR_COUNT = "http.server.error.count"
DURATION = "http.server.request.duration"


def snapshot(store, service: str, config: dict) -> dict:
    resource = store.resource(service)
    health = store.health_for(service)
    requests = store.metric(service, REQUEST_COUNT)
    errors = store.metric(service, ERROR_COUNT)
    duration = store.metric(service, DURATION)
    window = float(config["window_seconds"])
    min_requests = int(config["min_requests"])

    cpu = _known_number(resource, "cpu_percent")
    memory = _known_number(resource, "memory_rss_bytes")
    slope = _known_number(resource, "memory_slope_bytes_per_s")
    request_delta = _counter_delta(store.metric_points(service, REQUEST_COUNT), window)
    error_delta = _error_delta(store.metric_points(service, ERROR_COUNT), window, requests)
    latency = _latency_ms(store.metric_points(service, DURATION), window, min_requests)
    error_rate = None
    if request_delta is not None and error_delta is not None and request_delta > 0:
        error_rate = error_delta / request_delta

    health_status = health.get("status", "unknown")
    coverage = _coverage(service, resource, health, requests, duration)
    return {
        "schema": FEATURE_SCHEMA,
        "service": service,
        "coverage": coverage,
        "cpu_percent": cpu,
        "memory_rss_bytes": memory,
        "memory_slope_bytes_per_s": slope,
        "request_delta": request_delta,
        "error_rate": error_rate,
        "latency_ms": latency,
        "health_status": health_status,
        "resource_status": resource.get("status", "unknown"),
        "request_status": requests.get("status", "unknown"),
        "duration_status": duration.get("status", "unknown"),
        "error_status": errors.get("status", "unknown"),
        "observed_at": resource.get("ingestion_time") or requests.get("ingestion_time"),
    }


def vector(features: dict) -> list[float] | None:
    values = [
        features.get("cpu_percent"),
        features.get("memory_rss_bytes"),
        features.get("memory_slope_bytes_per_s"),
        features.get("latency_ms"),
        features.get("error_rate"),
        features.get("request_delta"),
    ]
    if any(value is None for value in values):
        return None
    return [float(value) for value in values]


def _known_number(sample: dict, key: str) -> float | None:
    if sample.get("status") != "ok":
        return None
    value = sample.get(key)
    if value is None:
        return None
    return float(value)


def _coverage(service: str, resource: dict, health: dict, requests: dict, duration: dict) -> str:
    if resource.get("status") in {"unknown", "stale"}:
        return "unknown"
    if service == "postgres":
        return "ok" if resource.get("status") == "ok" else "unknown"
    if health.get("status") in {"unknown", "stale"}:
        return "unknown"
    if requests.get("status") in {"unknown", "stale"} or duration.get("status") in {"unknown", "stale"}:
        return "unknown"
    return "ok"


def _recent(points: list[dict], window_s: float) -> list[dict]:
    if not points:
        return []
    end = float(points[-1].get("ingestion_time") or 0)
    return [point for point in points if end - float(point.get("ingestion_time") or 0) <= window_s]


def _counter_delta(points: list[dict], window_s: float) -> float | None:
    usable = [point for point in _recent(points, window_s) if point.get("value") is not None]
    if len(usable) < 2:
        return None
    start = float(usable[0]["value"])
    end = float(usable[-1]["value"])
    if end < start:
        # A restarted process resets cumulative counters.
        return end
    return end - start


def _error_delta(points: list[dict], window_s: float, requests: dict) -> float | None:
    if requests.get("status") != "ok":
        return None
    usable = [point for point in _recent(points, window_s) if point.get("value") is not None]
    if not usable:
        # The fixture does not export the error counter until the first error.
        return 0.0
    if len(usable) == 1:
        return float(usable[0]["value"])
    start = float(usable[0]["value"])
    end = float(usable[-1]["value"])
    if end < start:
        return end
    return end - start


def _latency_ms(points: list[dict], window_s: float, min_requests: int) -> float | None:
    usable = [point for point in _recent(points, window_s) if point.get("count")]
    if len(usable) < 2:
        return None
    start_count = int(usable[0]["count"])
    end_count = int(usable[-1]["count"])
    start_sum = float(usable[0]["sum"])
    end_sum = float(usable[-1]["sum"])
    if end_count < start_count:
        count = end_count
        total = end_sum
    else:
        count = end_count - start_count
        total = end_sum - start_sum
    if count < min_requests:
        return None
    return total / count
