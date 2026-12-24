"""HTTP servers for one reference-service role."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from contextlib import asynccontextmanager

import httpx
import uvicorn
from typing import Any

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.propagate import extract

from refapp.db import query_fault_delay_ms
from refapp.faults import FAULTS
from refapp.telemetry import record_request, setup_telemetry
from refapp.topology import DB_CLIENTS, SERVICE_PEERS

ROLE = os.environ.get("REF_ROLE", "")
# FastAPI's own telemetry adds spans and can install another exporter.
# The fixture keeps one explicit trace pipeline.
TELEMETRY_OFF = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}


def _peer_urls() -> list[tuple[str, str]]:
    urls = {
        "alpha": os.environ.get("URL_ALPHA", "http://alpha:8080"),
        "beta": os.environ.get("URL_BETA", "http://beta:8080"),
        "gamma": os.environ.get("URL_GAMMA", "http://gamma:8080"),
    }
    peers: list[tuple[str, str]] = []
    for peer in SERVICE_PEERS[ROLE]:
        if peer == "postgres":
            continue
        peers.append((peer, urls[peer]))
    return peers


def _spin(ms: int) -> int:
    deadline = time.perf_counter() + (ms / 1000)
    count = 0
    while time.perf_counter() < deadline:
        count += 1
    return count


async def _call_peer(client: httpx.AsyncClient, peer: str, url: str) -> dict:
    tracer = trace.get_tracer("refapp")
    with tracer.start_as_current_span(f"call {peer}", kind=trace.SpanKind.CLIENT) as span:
        span.set_attribute("ref.peer", peer)
        try:
            response = await client.get(f"{url}/work", timeout=5.0)
        except httpx.HTTPError as exc:
            span.set_attribute("error", True)
            span.record_exception(exc)
            return {"service": peer, "ok": False, "error": type(exc).__name__}
        try:
            data = response.json()
        except Exception:
            data = {}
        span.set_attribute("http.status_code", response.status_code)
        return {
            "service": peer,
            "ok": response.status_code == 200 and bool(data.get("ok", False)),
            "status": response.status_code,
            "elapsed_ms": data.get("elapsed_ms"),
            "trace_id": data.get("trace_id"),
            "error": data.get("error"),
            "downstream": data.get("downstream", []),
        }


def build_business(role: str) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.http = httpx.AsyncClient()
        yield
        await app.state.http.aclose()

    app = FastAPI(lifespan=lifespan, telemetry=TELEMETRY_OFF)

    @app.get("/live")
    async def live() -> dict:
        # Process liveness only. A dead dependency must not fail this route.
        return {"live": True, "service": role}

    @app.get("/ready")
    async def ready() -> dict:
        return {"ready": True, "service": role}

    @app.get("/work")
    async def work(request: Request) -> JSONResponse:
        # Span is started in this task so client and database spans stay on the
        # same trace. A BaseHTTPMiddleware layer can drop that context.
        parent = extract(request.headers)
        tracer = trace.get_tracer("refapp")
        with tracer.start_as_current_span(
            "GET /work",
            context=parent,
            kind=trace.SpanKind.SERVER,
        ) as span:
            span.set_attribute("ref.service", role)
            span.set_attribute("http.route", "/work")
            response = await _handle_work(request, span)
            context = span.get_span_context()
            trace_id = format(context.trace_id, "032x")
            response.headers["X-Trace-Id"] = trace_id
            elapsed_ms = 0.0
            try:
                elapsed_ms = float(json.loads(response.body).get("elapsed_ms") or 0)
            except Exception:
                elapsed_ms = 0.0
            record_request(elapsed_ms, response.status_code)
        return response

    return app


async def _handle_work(request: Request, span: trace.Span) -> JSONResponse:
    started = time.perf_counter()
    if FAULTS.http_errors:
        span.set_attribute("http.status_code", 500)
        span.set_attribute("ref.injected", "http_error")
        return _body(False, started, error="injected_http_error", status=500)

    db_delay_ms = None
    if ROLE in DB_CLIENTS:
        try:
            db_delay_ms = await _query_db()
        except Exception as exc:
            span.record_exception(exc)
            span.set_attribute("http.status_code", 503)
            return _body(False, started, error=type(exc).__name__, status=503)

    # Caller-local delay sits in alpha, before beta does any work.
    if ROLE == "alpha":
        await _injected_delay(span)

    peers = _peer_urls()
    if ROLE == "gateway":
        downstream = await asyncio.gather(
            *(_call_peer(request.app.state.http, peer, url) for peer, url in peers)
        )
        downstream = list(downstream)
    else:
        downstream = []
        for peer, url in peers:
            downstream.append(await _call_peer(request.app.state.http, peer, url))

    # Callee-local delay sits in beta after the database connection is closed.
    if ROLE == "beta":
        await _injected_delay(span)

    spin_ms = FAULTS.cpu_spin_ms
    if spin_ms > 0:
        with trace.get_tracer("refapp").start_as_current_span("cpu_spin") as spin:
            spins = _spin(spin_ms)
            spin.set_attribute("ref.spin_count", spins)
            spin.set_attribute("ref.spin_ms", spin_ms)

    ok = all(item["ok"] for item in downstream)
    status = 200 if ok else 502
    span.set_attribute("http.status_code", status)
    return _body(ok, started, downstream=downstream, db_delay_ms=db_delay_ms, status=status)


async def _query_db() -> int:
    ctx = otel_context.get_current()

    def run() -> int:
        token = otel_context.attach(ctx)
        try:
            return query_fault_delay_ms()
        finally:
            otel_context.detach(token)

    return await asyncio.to_thread(run)


async def _injected_delay(span: trace.Span) -> None:
    delay_ms = FAULTS.delay_ms
    if delay_ms <= 0:
        return
    with trace.get_tracer("refapp").start_as_current_span("injected_delay") as delay:
        delay.set_attribute("ref.delay_ms", delay_ms)
        span.set_attribute("ref.injected", "delay")
        await asyncio.sleep(delay_ms / 1000)


def _body(
    ok: bool,
    started: float,
    downstream: list | None = None,
    db_delay_ms: int | None = None,
    error: str | None = None,
    status: int = 200,
) -> JSONResponse:
    context = trace.get_current_span().get_span_context()
    payload: dict = {
        "service": ROLE,
        "ok": ok,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "trace_id": format(context.trace_id, "032x"),
        "downstream": downstream or [],
    }
    if db_delay_ms is not None:
        payload["db_delay_ms"] = db_delay_ms
    if error is not None:
        payload["error"] = error
    return JSONResponse(payload, status_code=status)


def build_control(role: str) -> FastAPI:
    app = FastAPI(telemetry=TELEMETRY_OFF)

    @app.get("/faults")
    def get_faults() -> dict:
        return FAULTS.snapshot(role)

    @app.post("/faults")
    def set_faults(body: dict[str, Any] = Body(...)) -> dict:
        FAULTS.apply(body)
        return FAULTS.snapshot(role)

    @app.delete("/faults")
    def clear_faults() -> dict:
        FAULTS.clear()
        return FAULTS.snapshot(role)

    return app


def _wait_until_listening(port: int) -> None:
    deadline = time.perf_counter() + 10
    while time.perf_counter() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"control port {port} did not open")


def main() -> None:
    if ROLE not in SERVICE_PEERS:
        raise SystemExit(f"REF_ROLE must be one of {', '.join(SERVICE_PEERS)}")
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    service_name = os.environ.get("OTEL_SERVICE_NAME", ROLE)
    setup_telemetry(service_name, endpoint or None)
    HTTPXClientInstrumentor().instrument()
    control_port = int(os.environ.get("REF_CONTROL_PORT", "9090"))
    business_port = int(os.environ.get("REF_BUSINESS_PORT", "8080"))
    control = build_control(ROLE)
    control_config = uvicorn.Config(
        control,
        host="0.0.0.0",
        port=control_port,
        log_level="warning",
        access_log=False,
    )
    control_server = uvicorn.Server(control_config)
    # Recent uvicorn skips signal capture when this runs off the main thread.
    thread = threading.Thread(target=control_server.run, name="ref-control", daemon=True)
    thread.start()
    _wait_until_listening(control_port)
    uvicorn.run(
        build_business(ROLE),
        host="0.0.0.0",
        port=business_port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
