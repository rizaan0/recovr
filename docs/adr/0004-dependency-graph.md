# ADR 0004 — Phase 4 graph and trace analysis prototype

**Status:** Accepted for the Phase 4 prototype only  
**Date:** 2026-12-25

This record covers dependency discovery and trace timing. It does not rank root causes.

## Decisions

1. Service edges are learned from trace parent/child relationships that cross service identities. The reference application's call map is not the discovery source.
2. A database node is named from span attributes such as `peer.service` or `db.system`.
3. A client span that names a peer without a matching callee span does not create an observed service edge.
4. Manual declarations are optional and remain `unverified` until a trace confirms them.
5. Trace analysis reports duration, self time, and downstream wait. Parallel child spans are combined by time union, not by summing overlapping waits.
6. Missing, incomplete, and malformed traces are marked incomplete. They do not invent edges.
7. Graph and trace context can be read next to Phase 3 anomalies. Scenario labels are not used.

## Consequences

Phase 5 can use this graph and timing evidence. A slow span is timing evidence only, not a root-cause verdict.
