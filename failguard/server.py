"""Query, ingestion, and on-request diagnosis API. This process does not recover."""

from __future__ import annotations

import gzip
import os
import threading
import time

import psutil
import uvicorn
from fastapi import FastAPI, Request, Response

from failguard.diagnose import DiagnosisBook, investigate_store
from failguard.engine import DetectionEngine
from failguard.features import snapshot
from failguard.graph import build_graph, load_declarations
from failguard.health import probe
from failguard.rules import candidates
from failguard.otlp import decode_metrics, decode_traces
from failguard.resources import collect
from failguard.store import TelemetryStore
from failguard.trace_analysis import analyze

STORE = TelemetryStore(stale_after_s=float(os.environ.get("FAILGUARD_STALE_AFTER", "15")))
ENGINE = DetectionEngine(STORE)
DECLARATIONS = load_declarations()
DIAGNOSES = DiagnosisBook()
app = FastAPI()
_stop = threading.Event()


async def _payload(request: Request) -> bytes:
    body = await request.body()
    encoding = request.headers.get("content-encoding", "").lower()
    # The collector compresses OTLP/HTTP exports with gzip by default.
    if encoding == "gzip" or body.startswith(b"\x1f\x8b"):
        return gzip.decompress(body)
    return body


def _poll() -> None:
    while not _stop.is_set():
        try:
            for sample in collect():
                if sample["status"] == "unknown" and sample.get("container_id") is None:
                    STORE.mark_resource_missing(sample["service"])
                else:
                    STORE.add_resource(sample)
            for sample in probe():
                STORE.add_health(sample)
            ENGINE.evaluate()
        except Exception:
            # Collection failure must not stop ingestion or the query API.
            pass
        _stop.wait(2)


@app.on_event("startup")
def startup() -> None:
    thread = threading.Thread(target=_poll, name="failguard-collect", daemon=True)
    thread.start()


@app.on_event("shutdown")
def shutdown() -> None:
    _stop.set()


@app.post("/v1/traces")
async def ingest_traces(request: Request) -> Response:
    STORE.add_spans(decode_traces(await _payload(request)))
    return Response(status_code=200)


@app.post("/v1/metrics")
async def ingest_metrics(request: Request) -> Response:
    for point in decode_metrics(await _payload(request)):
        STORE.add_metric(point)
    return Response(status_code=200)


@app.get("/v1/services")
def services() -> dict:
    return {"services": STORE.services()}


@app.get("/v1/services/{service}/metrics/{name}")
def metric(service: str, name: str) -> dict:
    return STORE.metric(service, name)


@app.get("/v1/services/{service}/resources")
def resource(service: str) -> dict:
    return STORE.resource(service)


@app.get("/v1/services/{service}/health")
def health(service: str) -> dict:
    return STORE.health_for(service)


@app.get("/v1/traces/{trace_id}")
def trace(trace_id: str) -> dict:
    return {"trace_id": trace_id, "spans": STORE.spans_for(trace_id)}


@app.get("/v1/traces/{trace_id}/analysis")
def trace_analysis(trace_id: str) -> dict:
    return analyze(trace_id, STORE.spans_for(trace_id))


@app.get("/v1/graph")
def graph(at: float | None = None) -> dict:
    return build_graph(STORE.recent_spans(), DECLARATIONS).snapshot(at)


@app.post("/v1/diagnose")
def diagnose_now() -> dict:
    return DIAGNOSES.add(investigate_store(STORE, ENGINE, DECLARATIONS))


@app.get("/v1/diagnoses")
def diagnoses() -> dict:
    return {"diagnoses": DIAGNOSES.recent(), "latest": DIAGNOSES.latest()}


@app.get("/v1/diagnoses/latest")
def latest_diagnosis() -> dict:
    latest = DIAGNOSES.latest()
    if latest is None:
        return {"status": "unknown", "diagnosis": None}
    return latest


@app.get("/v1/context")
def context(at: float | None = None) -> dict:
    cutoff = at if at is not None else time.time()
    anomalies = [
        item
        for item in ENGINE.recent()
        if item.get("start_time") is not None and item["start_time"] <= cutoff
    ]
    traces = []
    for trace_id in STORE.trace_ids()[-20:]:
        analysis = analyze(trace_id, STORE.spans_for(trace_id))
        traces.append(
            {
                "trace_id": trace_id,
                "status": analysis["status"],
                "root_duration_ms": analysis.get("root_duration_ms"),
                "critical_path": analysis.get("critical_path"),
            }
        )
    return {
        "at_time": cutoff,
        "anomalies": anomalies,
        "graph": build_graph(STORE.recent_spans(), DECLARATIONS).snapshot(cutoff),
        "traces": traces,
    }


@app.get("/v1/events")
def events() -> dict:
    return {"events": STORE.recent_events()}


@app.get("/v1/anomalies")
def anomalies() -> dict:
    return {"anomalies": ENGINE.recent(), "open": ENGINE.state()["open"]}


@app.get("/v1/coverage")
def coverage() -> dict:
    return ENGINE.state()


@app.get("/v1/services/{service}/features")
def features(service: str) -> dict:
    current = snapshot(STORE, service, ENGINE.config)
    return {
        "features": current,
        "baseline": ENGINE.baselines.get(service),
        "candidates": candidates(current, ENGINE.baselines.get(service), ENGINE.config),
    }


@app.get("/v1/self")
def self_health() -> dict:
    process = psutil.Process()
    return {
        "status": "ok",
        "rss_bytes": process.memory_info().rss,
        "cpu_percent": process.cpu_percent(interval=0.1),
        "ingestion_time": time.time(),
    }


def main() -> None:
    # Bind all interfaces so the collector container can reach this process
    # through host.docker.internal. Query clients still use localhost.
    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")
