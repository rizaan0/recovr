"""Evaluate detectors and record persistent anomalies. This module does not diagnose."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from failguard.baseline import BaselineBook
from failguard.detect_config import load_config
from failguard.features import snapshot
from failguard.iforest import IsolationForestBook
from failguard.rules import candidates


class DetectionEngine:
    def __init__(self, store, config: dict | None = None) -> None:
        self.store = store
        self.config = config or load_config()
        self.baselines = BaselineBook(int(self.config["warmup_samples"]))
        self.forest = IsolationForestBook(self.config)
        self.anomalies: deque[dict] = deque(maxlen=500)
        self.coverage: dict[str, dict] = {}
        self._hits: dict[tuple[str, str, str], int] = defaultdict(int)
        self._clears: dict[tuple[str, str, str], int] = defaultdict(int)
        self._open: dict[tuple[str, str, str], dict] = {}
        self._seen_up: set[str] = set()
        self._next_id = 1

    def evaluate(self) -> None:
        now = time.time()
        for service in self.config["services"]:
            features = snapshot(self.store, service, self.config)
            self.baselines.observe(features)
            if self.baselines.ready(service) and service not in self.forest.models:
                self.forest.fit(service, self.baselines.training_rows(service))
            self.coverage[service] = self._coverage_state(service, features)
            if features.get("health_status") == "up":
                self._seen_up.add(service)
            baseline_ready = self.baselines.ready(service)
            health_armed = service in self._seen_up and features.get("health_status") == "down"
            if not health_armed and (features["coverage"] != "ok" or not baseline_ready):
                continue
            baseline = self.baselines.get(service)
            rule_hits = candidates(features, baseline, self.config)
            if not health_armed:
                rule_hits = [item for item in rule_hits if item["detector"] != "rules.health"]
            elif features["coverage"] != "ok" or not baseline_ready:
                rule_hits = [item for item in rule_hits if item["detector"] == "rules.health"]
            active = {(item["detector"], item["signal"]): item for item in rule_hits}
            if features["coverage"] == "ok" and baseline_ready:
                forest = self.forest.score(service, features)
                if forest and forest["flagged"]:
                    active[(forest["detector"], forest["signal"])] = forest
            self._advance(service, active, now)

    def recent(self) -> list[dict]:
        return list(self.anomalies)

    def state(self) -> dict:
        return {
            "coverage": self.coverage,
            "baselines": self.baselines.as_dict(),
            "open": list(self._open.values()),
        }

    def _coverage_state(self, service: str, features: dict) -> dict:
        if features["coverage"] != "ok":
            status = "unknown"
        elif not self.baselines.ready(service):
            status = "warming"
        elif any(key[0] == service for key in self._open):
            status = "anomalous"
        else:
            status = "healthy"
        return {
            "service": service,
            "status": status,
            "telemetry": features["coverage"],
            "health_status": features["health_status"],
            "observed_at": features.get("observed_at"),
        }

    def _advance(self, service: str, active: dict, now: float) -> None:
        keys = {(service, detector, signal) for detector, signal in active}
        known = {key for key in list(self._hits) + list(self._open) if key[0] == service}
        for key in known | keys:
            detector, signal = key[1], key[2]
            if key in keys:
                self._hits[key] += 1
                self._clears[key] = 0
                if key not in self._open and self._hits[key] >= int(self.config["persistence_samples"]):
                    item = active[(detector, signal)]
                    event = {
                        "id": self._next_id,
                        "service": service,
                        "signal": signal,
                        "detector": detector,
                        "detector_version": self.config["version"],
                        "observed_value": item.get("observed_value"),
                        "unit": item.get("unit"),
                        "baseline": item.get("baseline"),
                        "reason": item.get("reason"),
                        "features": item.get("features"),
                        "score_is_probability": False,
                        "start_time": now,
                        "end_time": None,
                        "telemetry_quality": "ok",
                    }
                    self._next_id += 1
                    self._open[key] = event
                    self.anomalies.append(event)
            else:
                self._hits[key] = 0
                if key in self._open:
                    self._clears[key] += 1
                    if self._clears[key] >= int(self.config["recovery_samples"]):
                        event = self._open.pop(key)
                        event["end_time"] = now
