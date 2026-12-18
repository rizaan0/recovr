"""OpenTelemetry setup for the reference services.

Sampling is always on inside this fixture. That does not decide production sampling.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.propagate import set_global_textmap

def setup_telemetry(service_name: str, endpoint: str | None) -> None:
    set_global_textmap(TraceContextTextMapPropagator())
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": "failguard-ref",
        }
    )
    provider = TracerProvider(resource=resource)
    if endpoint:
        url = endpoint.rstrip("/")
        if not url.endswith("/v1/traces"):
            url = f"{url}/v1/traces"
        # Export on a background thread. A stalled collector must not add
        # seconds to the request that produced the span.
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=url, timeout=2),
                schedule_delay_millis=100,
                max_export_batch_size=64,
                export_timeout_millis=2000,
            )
        )
    trace.set_tracer_provider(provider)
