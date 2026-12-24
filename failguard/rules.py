"""Deterministic per-service rules. One sample is not enough to alert."""

from __future__ import annotations


def candidates(features: dict, baseline: dict | None, config: dict) -> list[dict]:
    found: list[dict] = []
    service = features["service"]
    if features.get("health_status") == "down":
        found.append(
            _candidate(
                service,
                "health",
                "rules.health",
                0,
                None,
                "health check is down",
                features,
            )
        )
    cpu = features.get("cpu_percent")
    if cpu is not None and cpu >= float(config["cpu_percent"]):
        found.append(
            _candidate(
                service,
                "cpu_percent",
                "rules.cpu",
                cpu,
                float(config["cpu_percent"]),
                f"CPU {cpu:.1f}% is at or above {config['cpu_percent']}%",
                features,
                unit="percent",
            )
        )
    memory = features.get("memory_rss_bytes")
    slope = features.get("memory_slope_bytes_per_s")
    base_memory = None if baseline is None else baseline.get("memory_rss_bytes")
    if slope is not None and slope >= float(config["memory_slope_bytes_per_s"]):
        found.append(
            _candidate(
                service,
                "memory_slope_bytes_per_s",
                "rules.memory",
                slope,
                float(config["memory_slope_bytes_per_s"]),
                f"memory slope {slope:.0f} B/s exceeds {config['memory_slope_bytes_per_s']}",
                features,
                unit="bytes_per_s",
            )
        )
    elif (
        memory is not None
        and base_memory
        and memory >= base_memory * float(config["memory_rss_ratio"])
        and memory - base_memory >= float(config["memory_growth_bytes"])
    ):
        found.append(
            _candidate(
                service,
                "memory_rss_bytes",
                "rules.memory",
                memory,
                base_memory,
                f"RSS {memory:.0f} grew past baseline {base_memory:.0f}",
                features,
                unit="bytes",
            )
        )
    latency = features.get("latency_ms")
    base_latency = None if baseline is None else baseline.get("latency_ms")
    if latency is not None:
        limit = float(config["latency_ms"])
        if base_latency:
            limit = max(limit, base_latency * float(config["latency_ratio"]))
        if latency >= limit:
            found.append(
                _candidate(
                    service,
                    "latency_ms",
                    "rules.latency",
                    latency,
                    limit,
                    f"window latency {latency:.1f} ms exceeds {limit:.1f} ms",
                    features,
                    unit="ms",
                )
            )
    error_rate = features.get("error_rate")
    request_delta = features.get("request_delta") or 0
    if (
        error_rate is not None
        and request_delta >= float(config["min_requests"])
        and error_rate >= float(config["error_rate"])
    ):
        found.append(
            _candidate(
                service,
                "error_rate",
                "rules.error_rate",
                error_rate,
                float(config["error_rate"]),
                f"error rate {error_rate:.2f} exceeds {config['error_rate']}",
                features,
                unit="ratio",
            )
        )
    return found


def _candidate(
    service: str,
    signal: str,
    detector: str,
    observed: float,
    reference: float | None,
    reason: str,
    features: dict,
    unit: str | None = None,
) -> dict:
    return {
        "service": service,
        "signal": signal,
        "detector": detector,
        "observed_value": observed,
        "unit": unit,
        "baseline": reference,
        "reason": reason,
        "features": {
            "cpu_percent": features.get("cpu_percent"),
            "memory_rss_bytes": features.get("memory_rss_bytes"),
            "latency_ms": features.get("latency_ms"),
            "error_rate": features.get("error_rate"),
            "health_status": features.get("health_status"),
        },
    }
