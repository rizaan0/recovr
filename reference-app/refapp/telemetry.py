"""OpenTelemetry setup for the reference services.

Sampling is always on inside this fixture. That does not decide production sampling.
Request metrics are recorded here. Container CPU, memory, and network are not
OpenTelemetry defaults; those are collected outside the application.
"""

from __future__ import annotations

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import set_global_textmap
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_REQUESTS = None
_ERRORS = None
_DURATION = None


def setup_telemetry(service_name: str, endpoint: str | None) -> None:
    global _REQUESTS, _ERRORS, _DURATION
    set_global_textmap(TraceContextTextMapPropagator())
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": "failguard-ref",
            "deployment.environment": "fixture",
        }
    )
    provider = TracerProvider(resource=resource)
    readers = []
    if endpoint:
        base = endpoint.rstrip("/")
        trace_url = base if base.endswith("/v1/traces") else f"{base}/v1/traces"
        metric_url = base[: -len("/v1/traces")] + "/v1/metrics" if base.endswith("/v1/traces") else f"{base}/v1/metrics"
        # Export on a background thread. A stalled collector must not add
        # seconds to the request that produced the span.
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=trace_url, timeout=2),
                schedule_delay_millis=100,
                max_export_batch_size=64,
                export_timeout_millis=2000,
            )
        )
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=metric_url, timeout=2),
                export_interval_millis=1000,
            )
        )
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=readers))
    meter = metrics.get_meter("refapp")
    _REQUESTS = meter.create_counter("http.server.request.count")
    _ERRORS = meter.create_counter("http.server.error.count")
    _DURATION = meter.create_histogram("http.server.request.duration", unit="ms")


def record_request(duration_ms: float, status_code: int) -> None:
    if _REQUESTS is None or _ERRORS is None or _DURATION is None:
        return
    attributes = {"http.route": "/work"}
    _REQUESTS.add(1, attributes)
    _DURATION.record(duration_ms, attributes)
    if status_code >= 500:
        _ERRORS.add(1, attributes)
