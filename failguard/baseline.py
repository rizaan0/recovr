"""Per-service baselines from warmup samples. Fault labels are not used."""

from __future__ import annotations

from statistics import median


class BaselineBook:
    def __init__(self, warmup_samples: int) -> None:
        self.warmup_samples = warmup_samples
        self._samples: dict[str, list[dict]] = {}
        self._frozen: dict[str, dict] = {}

    def observe(self, features: dict) -> None:
        service = features["service"]
        if features.get("coverage") != "ok":
            return
        bucket = self._samples.setdefault(service, [])
        if service in self._frozen and len(bucket) >= self.warmup_samples + 8:
            return
        bucket.append(features)
        if service not in self._frozen and len(bucket) >= self.warmup_samples:
            self._frozen[service] = _summarize(bucket[: self.warmup_samples])

    def ready(self, service: str) -> bool:
        return service in self._frozen

    def get(self, service: str) -> dict | None:
        return self._frozen.get(service)

    def training_rows(self, service: str) -> list[dict]:
        return list(self._samples.get(service, []))

    def as_dict(self) -> dict:
        return {service: dict(values) for service, values in self._frozen.items()}


def _summarize(samples: list[dict]) -> dict:
    summary = {}
    for key in (
        "cpu_percent",
        "memory_rss_bytes",
        "memory_slope_bytes_per_s",
        "latency_ms",
        "error_rate",
        "request_delta",
    ):
        values = [sample[key] for sample in samples if sample.get(key) is not None]
        summary[key] = median(values) if values else None
    summary["samples"] = len(samples)
    return summary
