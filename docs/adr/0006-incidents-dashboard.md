# ADR 0006 — Phase 6 incidents and dashboard prototype

**Status:** Accepted for the Phase 6 prototype only  
**Date:** 2026-12-25

This record covers incident grouping and the developer dashboard. It does not add recovery actions.

## Decisions

1. Incidents are stored in memory. Related anomalies are grouped from local signals, caller symptoms, and shared observed database clients. Independent concurrent faults stay in separate incidents.
2. Diagnosis is requested from the Phase 5 engine when an incident is created or updated. The dashboard displays the stored result and does not rank causes.
3. Acknowledgement does not resolve an incident. Automatic resolution requires ended anomalies, known telemetry, healthy checks, and a verification window.
4. Missing or stale telemetry blocks recovery. It is not treated as healthy.
5. The dashboard is static HTML and JavaScript served by the FailGuard API. It reads live backend endpoints.

## Consequences

Phase 7 can attach guarded actions to acknowledged incidents. Incident persistence across process restart remains open.
