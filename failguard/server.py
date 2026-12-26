"""Query, ingestion, diagnosis, and recovery-policy API. Docker control stays in the executor."""

from __future__ import annotations

import gzip
import os
import threading
import time
from pathlib import Path

import psutil
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from failguard.ci import smoke, validate, verify
from failguard.diagnose import DiagnosisBook, investigate_store
from failguard.experiments import ExperimentError, latest_report, request_stop, run_experiment
from failguard.incidents import IncidentBook
from failguard.engine import DetectionEngine
from failguard.features import snapshot
from failguard.graph import build_graph, load_declarations
from failguard.health import probe
from failguard.rules import candidates
from failguard.otlp import decode_metrics, decode_traces
from failguard.recovery import RecoveryBook
from failguard.resources import collect
from failguard.store import TelemetryStore
from failguard.trace_analysis import analyze

STORE = TelemetryStore(stale_after_s=float(os.environ.get("FAILGUARD_STALE_AFTER", "15")))
ENGINE = DetectionEngine(STORE)
DECLARATIONS = load_declarations()
DIAGNOSES = DiagnosisBook()
INCIDENTS = IncidentBook()
RECOVERY = RecoveryBook()
DASHBOARD = Path(__file__).with_name("dashboard")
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
            INCIDENTS.sync(STORE, ENGINE, DECLARATIONS)
            RECOVERY.evaluate(INCIDENTS.list(), STORE)
        except Exception:
            # Collection failure must not stop ingestion or the query API.
            # A monitoring failure must not execute recovery.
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


@app.get("/v1/incidents")
def incidents() -> dict:
    return {"incidents": INCIDENTS.list()}


@app.get("/v1/incidents/{incident_id}")
def incident(incident_id: int) -> dict:
    item = INCIDENTS.get(incident_id)
    if item is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return item


@app.post("/v1/incidents/{incident_id}/acknowledge")
def acknowledge_incident(incident_id: int) -> dict:
    item = INCIDENTS.acknowledge(incident_id)
    if item is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return item


@app.post("/v1/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: int) -> dict:
    item = INCIDENTS.resolve(incident_id)
    if item is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return item


@app.get("/v1/recovery")
def recovery() -> dict:
    return RECOVERY.snapshot()


@app.post("/v1/recovery/request")
def request_recovery(body: dict) -> dict:
    service = str(body.get("service") or "")
    action = str(body.get("action") or "restart")
    if action != "restart" or not service:
        raise HTTPException(status_code=400, detail="only a named service restart can be requested")
    return RECOVERY.request(service, INCIDENTS.list(), STORE)


@app.post("/v1/recovery/actions/{action_id}/approve")
def approve_recovery(action_id: int) -> dict:
    try:
        return RECOVERY.approve(action_id, STORE)
    except KeyError:
        raise HTTPException(status_code=404, detail="recovery action not found") from None


@app.post("/v1/recovery/actions/{action_id}/reject")
def reject_recovery(action_id: int) -> dict:
    try:
        return RECOVERY.reject(action_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="recovery action not found") from None


@app.get("/v1/ci/validate")
def ci_validate() -> dict:
    return validate()


@app.get("/v1/ci/smoke")
def ci_smoke() -> dict:
    return smoke()


@app.get("/v1/ci/verify")
def ci_verify() -> dict:
    return verify()


@app.get("/v1/experiments")
def experiments_status() -> dict:
    return latest_report()


@app.post("/v1/experiments/run")
def experiments_run(body: dict, request: Request) -> dict:
    token = _experiment_token(request)
    scenario = str(body.get("scenario") or "")
    confirm = bool(body.get("confirm"))
    target = body.get("target")
    try:
        return run_experiment(
            scenario,
            target=None if target is None else str(target),
            confirm=confirm,
            token=token,
            require_token=True,
        )
    except ExperimentError as error:
        raise HTTPException(status_code=403 if error.code == 2 else 400, detail=str(error)) from None


@app.post("/v1/experiments/stop")
def experiments_stop(request: Request) -> dict:
    token = _experiment_token(request)
    expected = os.environ.get("FAILGUARD_EXPERIMENT_TOKEN", "")
    if not expected or token != expected:
        raise HTTPException(status_code=403, detail="experiment token is missing or invalid")
    return request_stop()


def _experiment_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:]
    return request.headers.get("x-failguard-experiment-token")


@app.get("/")
def dashboard_root() -> FileResponse:
    return FileResponse(DASHBOARD / "index.html")


@app.get("/v1/self")
def self_health() -> dict:
    process = psutil.Process()
    return {
        "status": "ok",
        "rss_bytes": process.memory_info().rss,
        "cpu_percent": process.cpu_percent(interval=0.1),
        "ingestion_time": time.time(),
    }


if DASHBOARD.exists():
    app.mount("/dashboard", StaticFiles(directory=DASHBOARD, html=True), name="dashboard")


def main() -> None:
    # Bind all interfaces so the collector container can reach this process
    # through host.docker.internal. Query clients still use localhost.
    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")
