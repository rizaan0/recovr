# ADR 0003 — Phase 3 detection prototype

**Status:** Accepted for the Phase 3 prototype only  
**Date:** 2026-12-24

This record covers the first detector. It does not choose product SLO thresholds, ranking weights, or a long-term metrics store.

## Decisions

1. Detection reads the Phase 2 query store. It does not read scenario manifests or ground-truth labels.
2. Rules cover health, CPU, memory growth, windowed latency, and error rate. A candidate becomes an anomaly only after a persistence window.
3. Each service gets its own warmup baseline. Missing or stale telemetry leaves coverage `unknown`.
4. Isolation Forest is trained per service on warmup features. Its score is a ranking signal, not a probability, and it is compared with the rules rather than assumed better. The prototype uses an in-repo Isolation Forest because this host blocks scikit-learn's native library.
5. Window latency uses histogram count and sum deltas. Low request volume does not produce a latency alert.
6. Downstream services may be anomalous during a fault. Phase 3 records those symptoms and does not rank a root cause.

## Consequences

Phase 4 and Phase 5 can consume anomaly events. Thresholds in `failguard/detect.yaml` are fixture defaults and must be remeasured before any product claim.
