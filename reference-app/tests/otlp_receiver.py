"""Minimal OTLP/HTTP trace receiver for fixture tests."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest


def _value(any_value):
    kind = any_value.WhichOneof("value")
    if kind is None:
        return None
    return getattr(any_value, kind)


def _attrs(items) -> dict:
    return {item.key: _value(item.value) for item in items}


def decode_traces(payload: bytes) -> list[dict]:
    request = ExportTraceServiceRequest()
    request.ParseFromString(payload)
    spans: list[dict] = []
    for resource_spans in request.resource_spans:
        service = _attrs(resource_spans.resource.attributes).get("service.name", "")
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                start = int(span.start_time_unix_nano)
                end = int(span.end_time_unix_nano)
                spans.append(
                    {
                        "service": service,
                        "name": span.name,
                        "trace_id": span.trace_id.hex(),
                        "span_id": span.span_id.hex(),
                        "parent_span_id": span.parent_span_id.hex(),
                        "kind": int(span.kind),
                        "duration_ms": max(0.0, (end - start) / 1_000_000),
                        "attributes": _attrs(span.attributes),
                    }
                )
    return spans


class SpanStore:
    def __init__(self) -> None:
        self._spans: list[dict] = []
        self.errors: list[str] = []
        self._lock = threading.Lock()

    def add(self, spans: list[dict]) -> None:
        with self._lock:
            self._spans.extend(spans)

    def fail(self, message: str) -> None:
        with self._lock:
            self.errors.append(message)

    def clear(self) -> None:
        with self._lock:
            self._spans.clear()

    def for_trace(self, trace_id: str) -> list[dict]:
        with self._lock:
            return [span for span in self._spans if span["trace_id"] == trace_id]


class OtlpReceiver:
    def __init__(self, port: int = 14318) -> None:
        self.port = port
        self.store = SpanStore()
        self.container_endpoint = f"http://host.docker.internal:{port}"
        self.local_endpoint = f"http://127.0.0.1:{port}"
        store = self.store

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                payload = self.rfile.read(length)
                if self.path.rstrip("/").endswith("/v1/traces"):
                    try:
                        store.add(decode_traces(payload))
                    except Exception as exc:
                        store.fail(f"{type(exc).__name__}: {exc}")
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        self._httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="otlp-receiver", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
