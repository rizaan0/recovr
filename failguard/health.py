"""Black-box HTTP checks. A failed check is down, and a missing check is unknown."""

from __future__ import annotations

import time

import httpx

TARGETS = {
    "gateway": "http://127.0.0.1:18080/live",
    "alpha": "http://127.0.0.1:18081/live",
    "beta": "http://127.0.0.1:18082/live",
    "gamma": "http://127.0.0.1:18083/live",
}


def probe() -> list[dict]:
    samples = []
    for service, url in TARGETS.items():
        started = time.perf_counter()
        try:
            response = httpx.get(url, timeout=2)
            status = "up" if response.status_code == 200 else "down"
            code = response.status_code
        except httpx.HTTPError:
            status = "down"
            code = None
        samples.append(
            {
                "service": service,
                "check": "http",
                "url": url,
                "status": status,
                "status_code": code,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "ingestion_time": time.time(),
            }
        )
    return samples
