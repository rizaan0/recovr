# ADR 0002 — Phase 2 monitoring prototype

**Status:** Accepted for the Phase 2 prototype only  
**Date:** 2026-12-24

This record covers the first telemetry path. It does not close the product ADRs for long-term metrics storage, collector packaging, or the production resource agent.

## Decisions

1. The reference services export OTLP traces and request metrics to a separate OpenTelemetry Collector. The application keeps running if that collector is absent.
2. The collector redacts authorization headers, cookies, and database statement text, then forwards telemetry to a local query API.
3. The collector sending queue is bounded. A FailGuard outage can drop telemetry after the bound; it must not grow without limit.
4. Container CPU, memory, network bytes, and socket counts are collected by a host process using the Docker CLI. Application OpenTelemetry SDKs do not provide those signals.
5. Service identity is `service.name` plus namespace and environment. A recreated container keeps the same service identity. The container ID is stored as an observation.
6. Phase 2 stores telemetry in a bounded in-memory buffer and exposes it through a query API. Prometheus versus another metrics backend stays open.
7. Missing or stale telemetry is returned as `unknown` or `stale`, with null values. It is not returned as zero.
8. The monitoring process does not read scenario manifests or ground-truth labels.

## Consequences

A later phase can replace the in-memory store and the host Docker collector. Diagnosis must consume the query API, not the fixture's fault files.
