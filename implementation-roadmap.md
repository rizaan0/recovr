# FailGuard — Implementation Roadmap

**Purpose:** A staged plan for building a real, testable FailGuard product.  
**Rule:** Each phase must produce a working, measurable artifact before the next phase begins.

## Delivery strategy

Build one vertical slice at a time around a real multi-service application. Do not begin with a polished dashboard or a broad cloud platform. The first proof must show that FailGuard can collect telemetry from an existing application, detect a fault, distinguish a likely origin from downstream symptoms, and explain the result.

## Phase 0 — Research validation and product decisions

### Work
- Read and summarize the core references: Google SRE monitoring, OpenTelemetry Collector, MicroRCA, Sage, NeurIPS 2022 causal discovery, Prometheus instrumentation, Kubernetes probes and Docker security.
- Create architecture decision records for telemetry ingestion, resource collection, storage, CLI packaging and executor security.
- Define supported v1 deployment precisely: single-host Docker Compose plus OTLP/HTTP checks.
- Define terminology: service, dependency, anomaly, incident, candidate cause, root cause, downstream impact, action and recovery.
- Define threat model and privacy defaults.

### Exit criteria
- Approved `idea.md` and `architecture.md`.
- A list of unresolved decisions with prototype plans.
- No claim of universal deployment support or guaranteed root-cause certainty.

## Phase 1 — Real reference application and ground truth

### Work
Build or select a small but realistic multi-service application with:
- Frontend/API entry point.
- At least two backend services.
- Database and one optional queue/external dependency.
- Real HTTP calls and trace context propagation.
- Health/readiness endpoints.
- A reproducible load generator.

Avoid a hard-coded e-commerce-only product model. The reference app is a test fixture and should be replaceable by any Compose project.

Create fault scenarios with known ground truth:
- Slow dependency.
- CPU saturation in one service.
- Gradual memory growth.
- Service crash.
- Database connection exhaustion.
- Increased HTTP errors.
- Network delay/loss where supported.
- Traffic surge without a fault.
- Two concurrent faults.

Record which component was intentionally faulted and the expected downstream impact.

### Exit criteria
- Reproducible app startup and teardown.
- Trace context crosses service boundaries.
- Each fault scenario can be run repeatedly and cleaned up.
- A no-fault control scenario exists.

## Phase 2 — Telemetry foundation

### Work
- Deploy OpenTelemetry Collector.
- Receive OTLP traces and metrics.
- Add HTTP health checks.
- Add host/container resource collection for Docker Compose.
- Normalize service identity and environment.
- Capture CPU, memory/RSS, memory slope, network activity, sockets/connections where available, request traffic, latency distributions, error rate and dependency spans.
- Add deployment/restart events.
- Implement bounded buffering and collector-health monitoring.
- Redact secrets and sensitive attributes.

### Tests
- Missing telemetry is represented as unknown/stale, not zero.
- Service identity remains stable across container recreation.
- Trace relationships and timestamps are retained.
- Histograms preserve distribution data.
- Collector outage does not crash the monitored application.
- Resource overhead is measured.

### Exit criteria
- Live telemetry from the reference application is visible through an API/query.
- A developer can connect an existing Compose application using documented configuration.
- `failguard doctor` reports missing integrations and permission problems.

## Phase 3 — Baseline monitoring and anomaly detection

### Work
Implement independent detectors:
1. Explicit health and process-state rules.
2. Error-rate and latency threshold/persistence rules.
3. Resource saturation rules.
4. Trend/slope detection for slow memory growth.
5. Isolation Forest as an optional multivariate detector.

Define detector interfaces and versioned feature schemas. Establish per-service baselines. Add debounce, warmup and recovery windows.

### Tests
- Injected CPU/memory/latency/error faults are detected.
- No-fault traffic surge does not automatically become a service fault unless user-visible SLOs are violated.
- Low-volume services do not produce misleading quantile alerts.
- Model output is not treated as a probability.
- Compare Isolation Forest against threshold/statistical baselines.
- Measure precision, recall, false-positive rate and detection delay per fault type.

### Exit criteria
- Anomaly events are generated with service identity, evidence window and detector provenance.
- Monitoring works without root-cause diagnosis being enabled.

## Phase 4 — Dependency graph and trace analysis

### Work
- Ingest trace parent/child and client/server relationships.
- Build service-to-service and service-to-database/queue graph edges.
- Support manual dependency declarations.
- Preserve edge provenance and graph history.
- Derive critical-path contribution and downstream waiting time from spans.
- Add telemetry coverage indicators and trace sampling awareness.

### Tests
- Graph matches known reference-app dependencies.
- Graph updates when a service is redeployed or a dependency changes.
- Missing spans do not create false edges.
- Async and sampled traces are represented with incomplete-evidence markers.

### Exit criteria
- Dashboard/API can show a time-specific dependency graph.
- Incident analysis can retrieve graph context for the incident time window.

## Phase 5 — Root-cause diagnosis v1

### Work
Implement transparent candidate ranking:
- Candidate generation from anomalous nodes and relevant dependency nodes.
- Temporal onset analysis.
- Trace critical-path and downstream-wait analysis.
- Candidate-local resource/application abnormality.
- Dependency propagation consistency.
- Shared dependency/common host checks.
- Competing candidate and multiple-fault handling.
- Qualitative confidence and explicit inconclusive outcome.
- Evidence and counter-evidence explanation.

Create a labeled experiment corpus. Compare against simple baselines:
- Highest anomaly score.
- Earliest observed anomaly.
- Dependency-nearest anomalous service.
- Threshold-only rule.
- FailGuard combined ranking.

Do not implement complex causal discovery until the v1 corpus demonstrates where the transparent method fails. Then evaluate localized causal discovery approaches from the research literature as a separate experiment.

### Tests
- Payment/dependency slowdown: dependency is ranked above waiting caller when trace evidence supports it.
- Caller-only CPU fault: caller is ranked as candidate.
- Shared database failure: shared dependency is considered.
- Concurrent independent faults: multiple candidates can be returned.
- Missing traces: confidence is reduced or diagnosis is inconclusive.
- Temporal ambiguity: system does not force a root cause.
- Diagnosis result is deterministic for identical inputs and algorithm version.

### Exit criteria
- Top-1/top-3 diagnosis metrics are measured on held-out fault runs.
- Explanations are traceable to source telemetry.
- The system can abstain when evidence is inadequate.

## Phase 6 — Incident lifecycle and dashboard

### Work
- Incident grouping and lifecycle state machine.
- Timeline of anomaly, deployment, diagnosis, approval, action and verification events.
- Service map and health overview.
- Candidate cause panel with evidence and alternatives.
- Resource/application metric drill-down.
- Telemetry coverage and FailGuard self-health.
- CLI incident commands and API.

### Exit criteria
- A developer can go from an alert to evidence and diagnosis without manually correlating unrelated screens.
- Dashboard outage does not stop collection or local processing.

## Phase 7 — Guarded recovery and restricted executor

### Work
- Implement observe and recommend modes first.
- Design a restricted Docker executor with narrow typed operations and explicit target allowlists.
- Add policy validation, approval, cooldown, retry budget, circuit breaker and blast-radius checks.
- Support restart only for explicitly approved stateless services initially.
- Keep databases/stateful services observe-only.
- Capture pre-action evidence.
- Verify startup, readiness, user-visible health and sustained recovery.
- Stop after failed verification and escalate rather than looping.

### Tests
- Unknown service cannot be acted on.
- Stateful service cannot be restarted under default policy.
- Expired cooldown blocks action.
- Repeated failure exhausts retry budget.
- Executor unavailable results in no action.
- Dashboard/API cannot smuggle arbitrary Docker API operations.
- Failed restart does not mark incident resolved.
- Recovery-induced degradation is detected.

### Exit criteria
- Security review completed for executor threat model.
- All actions are auditable and policy-enforced.
- Guarded mode remains opt-in and disabled by default.

## Phase 8 — CI/CD and controlled experiments

### Work
- Provide GitHub Actions example and generic CLI commands.
- Validate configuration and instrumentation.
- Run smoke checks and post-deployment verification.
- Add isolated chaos experiment runner with target confirmation, blast-radius limits, abort conditions and cleanup.
- Produce machine-readable test reports.
- Support canary comparison where deployment environment provides control/canary cohorts.

### Exit criteria
- Pipeline fails only on explicit, deterministic checks in v1.
- Fault injection cannot target production accidentally through default configuration.
- Experiment results include ground truth and measured detection/diagnosis/recovery outcomes.

## Phase 9 — Hardening, packaging and developer experience

### Work
- Decide and implement CLI packaging after testing npm/npx vs Python packaging.
- `init`, `doctor`, `up`, `status`, `incidents`, `explain`, `policy validate`, `down`.
- Versioned config migration.
- Signed/pinned images and documented upgrade/rollback.
- Authentication and TLS for non-local deployment.
- Retention, resource limits and bounded queues.
- Backup/restore and uninstall that does not remove customer resources.
- Installation guides for an existing Compose project.
- Example integration for a second language/runtime to prove language independence.

### Exit criteria
- New developer can integrate using documentation without editing FailGuard internals.
- Install, upgrade, disable and uninstall are repeatable.
- FailGuard removal does not affect the customer application.
- Resource overhead and data retention are documented.

## Phase 10 — Beta validation and expansion

### Beta evaluation
Use multiple applications with different service shapes, not just the reference fixture:
- Node.js API + database.
- Python service + queue.
- A mixed-language service graph.
- A Compose app with partial/no application instrumentation using only black-box checks and resource metrics.

Measure:
- Detection precision/recall by failure type.
- Root-cause top-1/top-3 accuracy.
- False-positive incidents per service-day.
- MTTD and time-to-diagnosis.
- Recovery success and action safety.
- Resource overhead.
- Telemetry coverage.
- Setup time and configuration burden.

### Only after beta
Consider:
- Kubernetes operator/DaemonSet integration.
- Additional cloud providers.
- More remediation types.
- Advanced causal discovery.
- Multi-host coordination.
- Hosted control plane, only if product direction justifies it.

## 11. Required automated test strategy

### Unit tests
- Feature normalization and resampling.
- Baseline and detector behaviour.
- Graph operations and time-versioning.
- Candidate ranking and score explanation.
- Policy validation and action eligibility.
- Incident state transitions.
- Recovery verification logic.

### Integration tests
- OTLP ingestion.
- Collector pipeline.
- Compose resource collection.
- Trace propagation.
- Database migrations.
- Executor authorization.
- Dashboard/API integration.

### System/chaos tests
- Each fault scenario with ground truth.
- Concurrent faults.
- No-fault load/traffic surge.
- Missing/stale telemetry.
- FailGuard server/worker/storage outage.
- Agent restart and bounded-buffer recovery.
- Clock skew and delayed events.
- Recovery action failure.

### Regression dataset
Store experiment metadata, expected fault origin, downstream services, generated telemetry and expected diagnosis set. Keep train/tune and held-out test runs separate to avoid tuning on the evaluation set.

## 12. Definition of done for the first public MVP

A release is not ready merely because the dashboard works. It must demonstrate:

- Existing Docker Compose app can be onboarded without rewriting application architecture.
- OTLP and black-box signals can be ingested.
- Original resource monitoring is retained.
- At least several fault classes are detected and benchmarked.
- At least one downstream-cascade scenario is correctly distinguished from its likely origin.
- Inconclusive diagnoses are supported.
- Diagnosis explanations cite telemetry evidence.
- Observe/recommend modes work.
- Guarded restart is narrow, allowlisted and disabled by default.
- Recovery is verified against application health, not just process status.
- FailGuard outages do not take down the customer application.
- Security, privacy, resource overhead and known limitations are documented.

## 13. Instructions for the coding agent

When implementing from these documents:

1. Read all three documents before changing code.
2. Do not silently broaden the v1 scope.
3. Do not assume a particular cloud, language or application architecture.
4. Do not implement all phases in one pass.
5. Start with Phase 1 and Phase 2 vertical slices; keep the reference app as a replaceable test fixture.
6. Create ADRs for unresolved decisions before choosing libraries or infrastructure.
7. Add tests with every module.
8. Never enable automatic remediation by default.
9. Never expose unrestricted Docker socket access to the dashboard or diagnosis engine.
10. Do not invent successful benchmark results. Generate reports from actual experiment runs.
11. Keep code modular so the Docker adapter can later be replaced or complemented by Kubernetes/VM adapters.
12. Report completed work, tests run, failures, assumptions and remaining decisions at each milestone.

---
The roadmap is intentionally staged. A complete, validated vertical slice is more valuable than a broad but untested implementation.
