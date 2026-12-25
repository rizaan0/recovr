# ADR 0005 — Phase 5 diagnosis prototype

**Status:** Accepted for the Phase 5 prototype only  
**Date:** 2026-12-25

This record covers explainable candidate ranking. It does not choose calibrated probabilities, incident lifecycle, or recovery.

## Decisions

1. Diagnosis reads anomalies, health, the trace-derived graph, and span timing. It does not read scenario manifests or ground-truth labels.
2. A database node keeps the name observed in traces, such as `refdb`. Only the evaluation harness maps that name to the fixture origin `postgres`.
3. Ranking is deterministic and rule-ordered. Local resource, health, error, and self-time evidence outrank a caller that is mainly waiting. A shared database is considered when two clients show matching slow or failed database spans.
4. Each candidate records supporting, contradicting, and missing evidence. Confidence is qualitative: high, medium, low, or inconclusive.
5. Diagnosis runs on request through `POST /v1/diagnose` and is stored in memory.
6. The slowest service, the first anomaly, and correlation alone are not treated as proof of cause.

## Consequences

Phase 6 can attach these stored diagnoses to incidents. Ranking weights remain an open product decision until a larger labeled corpus exists.
