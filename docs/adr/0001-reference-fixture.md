# ADR 0001 — Reference fixture for Phase 1

**Status:** Accepted for the reference application only  
**Date:** 2026-12-18

This record covers the fixture that produces ground truth. It does not choose FailGuard's storage, collector packaging, CLI, ranking weights, or executor.

## Context

Phase 1 has to show, with a known call graph, which component was faulted and which other components only felt the effect. The repository had no application code. Product ADRs in architecture section 17 stay open.

## Decisions

1. The fixture is a Docker Compose project named `failguard-ref` with four Python HTTP services (`gateway`, `alpha`, `beta`, `gamma`) and Postgres. A load generator runs as a harness, not as a business service.
2. Call graph: `gateway` calls `alpha` and `gamma` in parallel. `alpha` calls `beta`. `beta` and `gamma` both query Postgres. `gamma` does not call `beta`.
3. Service language is Python 3.12. CPU saturation is a child process plus a request-path spin, because a thread burn under the GIL does not show up as container CPU. This does not select the FailGuard control-plane language.
4. Faults are applied through a per-service control port. `/live` does not consult dependencies. Scenario manifests, not Compose `depends_on`, are the causal labels.
5. A local delay in `beta` runs only after its database connection is closed, so a slow `beta` cannot exhaust Postgres and take `gamma` with it.
6. Traces use W3C context and 100% sampling. Tests collect OTLP/HTTP in a harness receiver. Production sampling and retention stay open.
7. A queue is deferred. Packet loss and kernel network delay are not Phase 1 exit criteria.

## Consequences

Later phases can replace this Compose project. Diagnosis code must read the scenario manifest for origin, downstream effect, and harness exclusion. It must not treat the harness or the entry service as the cause merely because latency is highest there.
