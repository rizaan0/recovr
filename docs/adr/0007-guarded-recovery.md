# ADR 0007 — Phase 7 guarded recovery prototype

**Status:** Accepted for the Phase 7 prototype only  
**Date:** 2026-12-26

This record covers the first recovery path. It does not enable automatic remediation by default.

## Decisions

1. Recovery mode defaults to `observe`. The restart allowlist defaults to empty. Guarded execution is opt-in.
2. A restart is recommended only when diagnosis status is `diagnosed`, the top cause is an allowlisted stateless service, and that service's health check is down.
3. Databases and other stateful services stay observe-only. `postgres` and the observed name `refdb` cannot be restarted.
4. The FailGuard API and dashboard never receive unrestricted Docker control. A separate executor listens on `127.0.0.1:8091`, requires a shared token, and accepts only `restart` plus a Compose service name.
5. Recommend mode waits for developer approval. Policy is re-checked at execution. Cooldown is 60 seconds and the retry budget is 1.
6. Success is recorded only after `/live` and `/ready` stay healthy through the verification window. A failed restart leaves the incident open.
7. Every recommendation, approval, execution, result, and block is kept in an in-memory audit log with timestamps and reasons.

## Consequences

The product ADR for restricted Docker executor design remains open. Persistence of recovery audit records across process restart is also open.
