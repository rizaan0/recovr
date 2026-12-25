"""Decode OTLP protobuf traces and metrics into the Phase 2 store."""

from __future__ import annotations

import time

from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from failguard.identity import attribute_map, redact, service_name


def decode_traces(payload: bytes) -> list[dict]:
    request = ExportTraceServiceRequest()
    request.ParseFromString(payload)
    spans: list[dict] = []
    ingested = time.time()
    for resource_spans in request.resource_spans:
        resource = redact(attribute_map(resource_spans.resource.attributes))
        service = service_name(resource)
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                start = int(span.start_time_unix_nano)
                end = int(span.end_time_unix_nano)
                spans.append(
                    {
                        "service": service,
                        "namespace": resource.get("service.namespace"),
                        "environment": resource.get("deployment.environment"),
                        "name": span.name,
                        "trace_id": span.trace_id.hex(),
                        "span_id": span.span_id.hex(),
                        "parent_span_id": span.parent_span_id.hex(),
                        "kind": int(span.kind),
                        "status_code": int(span.status.code),
                        "start_time_unix_nano": start,
                        "end_time_unix_nano": end,
                        "duration_ms": max(0.0, (end - start) / 1_000_000),
                        "attributes": redact(attribute_map(span.attributes)),
                        "ingestion_time": ingested,
                    }
                )
    return spans


def decode_metrics(payload: bytes) -> list[dict]:
    request = ExportMetricsServiceRequest()
    request.ParseFromString(payload)
    points: list[dict] = []
    ingested = time.time()
    for resource_metrics in request.resource_metrics:
        resource = redact(attribute_map(resource_metrics.resource.attributes))
        service = service_name(resource)
        if service is None:
            continue
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                points.extend(_points_for(metric, service, resource, ingested))
    return points


def _points_for(metric, service: str, resource: dict, ingested: float) -> list[dict]:
    kind = metric.WhichOneof("data")
    if kind == "sum":
        return [_number_point(metric.name, "sum", point, service, resource, ingested) for point in metric.sum.data_points]
    if kind == "gauge":
        return [_number_point(metric.name, "gauge", point, service, resource, ingested) for point in metric.gauge.data_points]
    if kind == "histogram":
        decoded = []
        for point in metric.histogram.data_points:
            decoded.append(
                {
                    "service": service,
                    "namespace": resource.get("service.namespace"),
                    "environment": resource.get("deployment.environment"),
                    "name": metric.name,
                    "kind": "histogram",
                    "unit": metric.unit,
                    "count": int(point.count),
                    "sum": float(point.sum),
                    "bucket_counts": [int(value) for value in point.bucket_counts],
                    "explicit_bounds": [float(value) for value in point.explicit_bounds],
                    "attributes": redact(attribute_map(point.attributes)),
                    "event_time_unix_nano": int(point.time_unix_nano),
                    "ingestion_time": ingested,
                    "value": None,
                }
            )
        return decoded
    return []


def _number_point(name: str, kind: str, point, service: str, resource: dict, ingested: float) -> dict:
    value_kind = point.WhichOneof("value")
    value = getattr(point, value_kind) if value_kind else None
    return {
        "service": service,
        "namespace": resource.get("service.namespace"),
        "environment": resource.get("deployment.environment"),
        "name": name,
        "kind": kind,
        "value": value,
        "attributes": redact(attribute_map(point.attributes)),
        "event_time_unix_nano": int(point.time_unix_nano),
        "ingestion_time": ingested,
    }
