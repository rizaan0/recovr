from __future__ import annotations

import time
from pathlib import Path

from failguard.detect_config import load_config
from failguard.engine import DetectionEngine
from failguard.features import snapshot
from failguard.iforest import IsolationForestBook
from failguard.rules import candidates
from fakes import FakeStore


def _config(**overrides) -> dict:
    config = load_config()
    config.update(overrides)
    config["isolation_forest"] = {**config["isolation_forest"], "enabled": False}
    return config


def _warm(engine: DetectionEngine, store: FakeStore, service: str = "beta") -> None:
    for index in range(engine.config["warmup_samples"] + 8):
        store.set_service(service, requests=10 + index * 6, latency_count=10 + index * 6, latency_sum=200 + index * 120)
        engine.evaluate()


def test_missing_telemetry_is_unknown_not_healthy():
    store = FakeStore()
    engine = DetectionEngine(store, _config())
    engine.evaluate()
    assert engine.coverage["beta"]["status"] == "unknown"
    assert engine.recent() == []


def test_isolated_cpu_spike_does_not_alert():
    store = FakeStore()
    engine = DetectionEngine(store, _config())
    _warm(engine, store)
    store.set_service("beta", cpu=95, requests=80, latency_count=80, latency_sum=1600)
    engine.evaluate()
    store.set_service("beta", cpu=6, requests=86, latency_count=86, latency_sum=1720)
    engine.evaluate()
    assert engine.recent() == []


def test_persistent_cpu_breach_records_reason():
    store = FakeStore()
    engine = DetectionEngine(store, _config())
    _warm(engine, store)
    for index in range(engine.config["persistence_samples"]):
        store.set_service(
            "beta",
            cpu=92,
            requests=90 + index * 6,
            latency_count=90 + index * 6,
            latency_sum=1800 + index * 120,
        )
        engine.evaluate()
    events = engine.recent()
    assert events
    event = events[0]
    assert event["service"] == "beta"
    assert event["signal"] == "cpu_percent"
    assert event["detector"] == "rules.cpu"
    assert event["reason"]
    assert event["start_time"]
    assert event["observed_value"] == 92


def test_low_volume_latency_does_not_alert():
    store = FakeStore()
    config = _config()
    features = snapshot(store, "beta", config)
    store.set_service("beta", requests=2, latency_count=2, latency_sum=2000)
    store.set_service("beta", requests=3, latency_count=3, latency_sum=3000)
    features = snapshot(store, "beta", config)
    assert features["latency_ms"] is None
    assert candidates(features, {"latency_ms": 20, "memory_rss_bytes": 40_000_000}, config) == []


def test_persistent_latency_breach_records_reason():
    store = FakeStore()
    engine = DetectionEngine(store, _config(window_seconds=1))
    _warm(engine, store)
    time.sleep(1.1)
    count = 10 + (engine.config["warmup_samples"] + 8) * 6
    total = 200 + (engine.config["warmup_samples"] + 8) * 120
    for index in range(engine.config["persistence_samples"] + 2):
        count += 6
        total += 6 * 800
        store.set_service("beta", requests=count, latency_count=count, latency_sum=total)
        engine.evaluate()
    events = [event for event in engine.recent() if event["signal"] == "latency_ms"]
    assert events
    assert events[0]["service"] == "beta"
    assert events[0]["observed_value"] >= 500


def test_isolation_forest_score_is_not_a_probability():
    config = load_config()
    book = IsolationForestBook(config)
    samples = []
    for index in range(12):
        samples.append(
            {
                "cpu_percent": 5 + (index % 3),
                "memory_rss_bytes": 40_000_000 + index,
                "memory_slope_bytes_per_s": 0,
                "latency_ms": 20,
                "error_rate": 0,
                "request_delta": 8,
            }
        )
    assert book.fit("beta", samples)
    scored = book.score(
        "beta",
        {
            "cpu_percent": 6,
            "memory_rss_bytes": 40_000_010,
            "memory_slope_bytes_per_s": 0,
            "latency_ms": 21,
            "error_rate": 0,
            "request_delta": 8,
        },
    )
    assert scored is not None
    assert scored["score_is_probability"] is False
    assert "probability" in scored["reason"]


def test_detector_code_does_not_read_scenario_labels():
    root = Path(__file__).resolve().parents[1]
    names = [
        "engine.py",
        "rules.py",
        "baseline.py",
        "features.py",
        "iforest.py",
        "detect_config.py",
        "detect.yaml",
    ]
    text = "\n".join((root / name).read_text(encoding="utf-8") for name in names)
    assert "scenarios" not in text
    assert "must_not_rank" not in text
    assert "downstream_effects" not in text
    assert "origins" not in text
