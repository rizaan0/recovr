import time

from failguard.resources import _bytes, _percent
from failguard.store import TelemetryStore


def test_old_metric_is_stale_and_keeps_its_last_value():
    store = TelemetryStore(stale_after_s=1)
    store.add_metric(
        {
            "service": "beta",
            "name": "http.server.request.count",
            "value": 4,
            "ingestion_time": time.time() - 5,
        }
    )
    point = store.metric("beta", "http.server.request.count")
    assert point["status"] == "stale"
    assert point["value"] == 4


def test_missing_metric_is_unknown_not_zero():
    store = TelemetryStore()
    point = store.metric("beta", "http.server.request.count")
    assert point["status"] == "unknown"
    assert point["value"] is None


def test_missing_resource_is_unknown_not_zero():
    store = TelemetryStore()
    sample = store.resource("alpha")
    assert sample["status"] == "unknown"
    assert sample["cpu_percent"] is None
    assert sample["memory_rss_bytes"] is None


def test_gzip_payload_is_accepted():
    import gzip

    from failguard.server import _payload

    class FakeRequest:
        headers = {"content-encoding": "gzip"}

        async def body(self):
            return gzip.compress(b"otlp")

    import asyncio

    assert asyncio.run(_payload(FakeRequest())) == b"otlp"


def test_docker_stat_parsers_keep_units():
    assert _percent("12.5%") == 12.5
    assert _bytes("2MiB") == 2 * 1024 * 1024
    assert _bytes("1.5kB") == 1500


def test_monitoring_code_does_not_read_scenario_labels():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    assert "scenarios" not in text
    assert "must_not_rank" not in text
    assert "downstream_effects" not in text
