# ADR 0008 — Phase 8 CI and controlled experiments prototype

**Status:** Accepted for the Phase 8 prototype only  
**Date:** 2026-12-26

This record covers CI checks and staging fault experiments. It does not add canary comparison.

## Decisions

1. CI systems use a provider-agnostic CLI. GitHub Actions is only an example wrapper around `python -m failguard ci ...`.
2. Configuration validation, smoke checks, and post-deployment verification return JSON and exit `0` or `1`. Blocking versus warning health failures are configured in `failguard/ci.yaml`.
3. Fault experiments are disabled by default. A run requires an enabled test/staging environment, an allowlisted target, a predefined scenario id, a duration limit, and explicit confirmation. The HTTP API also requires `FAILGUARD_EXPERIMENT_TOKEN`.
4. Production experiments are rejected. The dashboard cannot start experiments. The experiment interface accepts scenario ids, not shell commands.
5. Cleanup always runs after success, failure, or emergency stop. The application must return to `/live` and gateway `/work` before the experiment is marked recovered.
6. Scenario manifests are used only to inject a predefined fault and to score results. Detection and diagnosis still do not read those labels.
7. Canary comparison is omitted because the reference deployment has no control/canary cohorts.

## Consequences

A passing CI result is not proof that the application is completely reliable. Experiment reports remain local JSON files under `failguard/reports/`.
