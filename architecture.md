# FailGuard — System Architecture

**Status:** Proposed architecture for the first real implementation  
**Primary deployment target:** Self-hosted, single-host Docker Compose  
**Design constraint:** Keep core domain logic independent of Docker, dashboard, CLI and any one telemetry backend.

## 1. Architecture goals

- Integrate with an existing application with minimal changes.
- Preserve original resource monitoring while adding application telemetry.
- Support multiple languages through OpenTelemetry rather than a mandatory FailGuard SDK.
- Distinguish anomaly detection from root-cause diagnosis and remediation.
- Provide explainable, evidence-backed incident output.
- Fail safely when telemetry, the dashboard or FailGuard services are unavailable.
- Make destructive actions opt-in, narrow and auditable.
- Keep the first implementation achievable by a small team.

## 2. Logical architecture

```mermaid
flowchart TB
  subgraph APP["Customer application"]
    S1["Service A"]
    S2["Service B"]
    S3["Database / Queue"]
    S1 --> S2
    S2 --> S3
  end

  subgraph COLLECT["Collection layer"]
    OI["OpenTelemetry SDKs / existing exporters"]
    OC["OTel Collector"]
    HOST["FailGuard host/container collector"]
    PROBE["Black-box HTTP checks"]
  end

  S1 -. telemetry .-> OI
  S2 -. telemetry .-> OI
  S3 -. telemetry .-> OI
  OI --> OC
  HOST --> INGEST
  PROBE --> INGEST
  OC --> INGEST["FailGuard ingestion API"]

  subgraph CORE["FailGuard control plane"]
    INGEST --> NORMAL["Normalization and enrichment"]
    NORMAL --> STORE["Time-series / event storage"]
    NORMAL --> DETECT["Anomaly detection"]
    DETECT --> RCA["Root-cause diagnosis"]
    RCA --> POLICY["Policy and safety engine"]
    POLICY --> EXEC["Restricted action executor"]
    RCA --> INCIDENT["Incident and explanation service"]
    EXEC --> VERIFY["Recovery verification"]
    VERIFY --> INCIDENT
  end

  INCIDENT --> UI["Dashboard / CLI / API"]
  EXEC --> APP
```

The diagram is logical, not a requirement that every box be a separate microservice. For v1, deploy a small number of processes/containers and maintain clear module boundaries.

## 3. Deployment topology for v1

Recommended initial Compose deployment:
- `failguard-server`: ingestion API, configuration API, incident API and orchestration.
- `failguard-worker`: asynchronous normalization, detection, diagnosis and verification jobs.
- `failguard-collector`: OpenTelemetry Collector distribution/configuration for OTLP and supported receivers.
- `failguard-store`: PostgreSQL for configuration, service graph metadata, incidents, policies and audit records.
- `failguard-metrics-store`: initially either a small built-in time-series store or a Prometheus-compatible backend. Decide after a storage prototype; avoid storing every raw metric sample in PostgreSQL.
- `failguard-dashboard`: optional web UI.
- `failguard-executor`: separate, narrow component for approved actions; disabled unless configured.

For early development, server and worker can share one codebase and possibly one process mode. Avoid premature microservice proliferation.

### Why not one sidecar per monitored service?

The original project used per-service sidecars and local decision loops. Preserve service-specific baselines and isolated diagnosis state, but do not assume that a physical sidecar per service is always the best production design. It multiplies resource overhead and complicates deployment. A host-level collector plus logical per-service workers is a better default to prototype. Kubernetes can later use DaemonSets, operators or sidecars when required.

## 4. Integration model

### 4.1 Telemetry-first integration

Preferred data path:
1. Application emits OTLP traces/metrics/logs using language auto-instrumentation or existing SDKs.
2. Customer's existing OpenTelemetry Collector or FailGuard-managed Collector receives telemetry.
3. Collector exports selected signals to FailGuard's OTLP ingestion endpoint.
4. FailGuard normalizes resources, service identity, timestamps and attributes.

Support Prometheus scrape endpoints as an additional metric input. Support external black-box HTTP checks even when application instrumentation is absent.

OpenTelemetry does not provide storage or dashboards by itself. FailGuard must supply or integrate with storage and visualization.

### 4.2 Resource monitoring

A host/container collector obtains:
- CPU usage and throttling where available.
- RSS/working-set memory and memory growth.
- Network throughput and connection counts where available.
- Process/container state, restarts and exit codes.
- Host saturation signals such as disk and load where supported.

Use platform-specific adapters. Do not assume Linux cgroup metrics exist on every host or that container metrics have identical meaning across operating systems.

### 4.3 Service identity

Every observation must map to a stable logical service identity. Use OpenTelemetry resource attributes where available:
- `service.name`
- `service.namespace`
- `service.instance.id`
- deployment environment
- container/workload identity
- host identity

Allow explicit mapping in `failguard.yaml`. Avoid using ephemeral container IDs as the only service identity.

### 4.4 Configuration contract

Illustrative configuration; schema and names should be validated before implementation:

```yaml
version: 1

project:
  name: sample-app
  environment: staging

telemetry:
  otlp_endpoint: http://failguard-collector:4317

services:
  api:
    identity:
      service_name: api
    health:
      type: http
      endpoint: http://api:3000/health
    depends_on:
      - payments
      - database
    monitoring:
      mode: standard
    recovery:
      mode: observe

  payments:
    identity:
      service_name: payments
    health:
      type: http
      endpoint: http://payments:3001/health
    depends_on:
      - database
    recovery:
      mode: guarded
      allowed_actions:
        - restart
      max_attempts: 1
      cooldown_seconds: 300

  database:
    identity:
      service_name: database
    kind: stateful
    recovery:
      mode: observe
```

Important:
- Dependencies are hints and observed relationships, not proof of causality.
- `depends_on` in Compose is not equivalent to runtime health or causal dependency.
- Health endpoints must be configured with correct semantics. A liveness endpoint should not fail merely because a downstream dependency is temporarily unavailable.
- Unknown services default to observe-only.
- Stateful services default to no automated restart.

## 5. Telemetry data model

### 5.1 Signal categories

Infrastructure:
- CPU usage, CPU throttling, memory RSS/working set, memory slope.
- Network bytes/packets, connection/socket counts.
- Process/container lifecycle and restart events.
- Disk I/O and filesystem pressure where supported.

Application:
- Request count/traffic.
- Request duration histogram and derived quantiles.
- Error count/rate and error categories.
- In-flight requests, queue depth and worker saturation where instrumented.
- Dependency client-call duration/error.
- Database and messaging operations where instrumentation exists.

Black-box:
- Endpoint availability.
- Response status and latency.
- Optional synthetic transaction checks, configured explicitly.

Events:
- Deployments, config changes, restarts, scaling events, health transitions, manual annotations and FailGuard actions.

### 5.2 Metric semantics

Use correct instrument types:
- Counters for cumulative request/error totals.
- Gauges for current CPU/memory/connections/in-flight requests.
- Histograms for latency and request size distributions.

Do not average precomputed percentiles across services or time windows. Preserve histogram buckets or a suitable distribution representation for aggregation.

### 5.3 Data normalization

Normalize:
- Event time and ingestion time separately.
- Units and metric names.
- Service identity and environment.
- Resource attributes.
- Trace/span IDs and parent relationships.
- Missing/stale telemetry markers.

Do not silently interpret missing telemetry as zero. Missing data should create a coverage/collector-health state.

### 5.4 Cardinality and privacy

- Avoid unbounded labels such as raw URLs, user IDs, request IDs and arbitrary exception text.
- Redact secrets, authorization headers, cookies, query parameters and sensitive payloads.
- Do not capture database query parameter values by default.
- Configure retention by signal type.
- Provide local-only/self-hosted operation.
- Make outbound telemetry/export destinations explicit.

## 6. Dependency graph

Represent a time-versioned directed graph:
- Nodes: service, database, queue, external dependency, host/workload.
- Edges: observed call, configured dependency, messaging relationship, hosting relationship.
- Edge attributes: source, confidence, observed request volume, latency, error rate, first/last seen.
- Node attributes: service identity, environment, owner, stateful/stateless classification, telemetry coverage.

Evidence precedence:
1. Trace-derived request relationships.
2. Observed protocol/network relationships where trustworthy.
3. Explicit developer configuration.
4. Inferred/heuristic relationships.

Do not merge contradictory sources without preserving provenance. A configured dependency may be optional or unused at runtime; an observed edge may be sampled and therefore incomplete.

Graph changes must be time-versioned so diagnosis uses the topology that existed during the incident.

## 7. Anomaly detection pipeline

### 7.1 Detection layers

**Layer A — deterministic rules**
- Health check failures.
- Error-rate/SLO threshold breaches.
- Sustained latency changes.
- Resource saturation.
- Restart loops and process exits.
- Missing telemetry/collector failure.

**Layer B — baseline and trend detection**
- Per-service rolling baselines.
- Seasonality-aware comparisons only when enough history exists.
- Rate-of-change and slope features for gradual memory/CPU growth.
- Minimum sample volume and persistence windows.

**Layer C — multivariate anomaly model**
- Retain Isolation Forest as an optional detector inspired by the original project.
- Train/fit per service or comparable workload class, not a single universal model.
- Use robust scaling and explicit feature versioning.
- Treat anomaly score as a ranking signal, not a probability.
- Do not allow model output alone to trigger recovery.
- Compare against threshold-only and simpler statistical baselines.

### 7.2 Feature set

Candidate features:
- CPU utilization and throttling.
- RSS/working set and memory growth slope.
- Network throughput.
- Active connections/sockets.
- Request rate.
- Error rate.
- Latency histogram-derived features.
- In-flight requests/queue depth.
- Dependency latency and failure ratio.
- Host saturation context.

Only include features with known collection semantics and sufficient data quality. Avoid mixing metrics sampled at incompatible intervals without resampling and documenting it.

### 7.3 Event generation

An anomaly event contains:
- `service_id`
- `signal_name`
- `observed_value` and unit
- baseline/threshold reference
- start/end time
- severity
- detector type and version
- evidence window
- telemetry quality indicator

Use debounce and recovery windows to prevent alert flapping. Keep anomaly detection independent from incident creation and root-cause ranking.

## 8. Root-cause diagnosis engine

### 8.1 Inputs

- Anomaly events and their time windows.
- Service dependency graph and edge provenance.
- Trace spans and critical-path timing.
- Resource/application metrics.
- Health checks and black-box symptoms.
- Deployment/configuration events.
- Historical incident and recovery outcomes, if available.

### 8.2 Proposed v1 algorithm: explainable candidate ranking

Do not implement full causal discovery as the first version. Begin with a transparent scoring/ranking model whose features and weights can be tested.

For each incident:
1. Build an incident window around the first user-visible symptom.
2. Find affected services and dependency ancestors/descendants in the graph.
3. Generate candidate origin nodes from abnormal services and relevant infrastructure/dependency nodes.
4. Estimate onset time for each signal using persistence-aware change detection.
5. Calculate trace evidence: time spent in child/dependency spans, error propagation, failed calls and critical-path contribution.
6. Calculate intrinsic evidence: candidate's own CPU/memory/network/application saturation and local health.
7. Calculate propagation evidence: whether dependent services become abnormal after the candidate.
8. Check competing candidates and common shared dependencies.
9. Rank candidates; include evidence and counter-evidence.
10. Return inconclusive when telemetry coverage or evidence is insufficient.

Illustrative score components (weights must be learned/tuned and validated; do not hard-code as scientific truth):
- Temporal precedence.
- Trace critical-path contribution.
- Dependency plausibility.
- Candidate's own abnormality.
- Downstream propagation consistency.
- Shared-infrastructure confounder penalty.
- Telemetry quality and coverage.

The scoring function should be deterministic and versioned. Each result must expose the component contributions.

### 8.3 Important diagnosis edge cases

- Multiple simultaneous root causes.
- A common host/network/database dependency causing several services to fail.
- A downstream service with its own independent fault.
- Cyclic dependencies.
- Asynchronous messaging where trace context is incomplete.
- Sampling gaps and missing spans.
- Clock skew and delayed telemetry.
- Deployment changes that coincide with unrelated incidents.
- Low traffic where latency/error estimates are statistically weak.
- External dependencies outside the monitored environment.

Never infer “root cause” solely from “first anomaly observed.” Sampling intervals and detection thresholds can make onset order misleading.

### 8.4 Confidence semantics

Initially use qualitative categories:
- High: multiple independent evidence sources agree.
- Medium: graph and temporal evidence agree but important signals are missing.
- Low: one weak signal or ambiguous propagation.
- Inconclusive: insufficient or conflicting evidence.

Only expose numeric probabilities after calibration on labeled experiments and production feedback. Show evidence, alternative candidates and missing telemetry.

### 8.5 LLM boundary

An LLM may summarize an already-computed incident, explain metrics in plain language or help navigate evidence. It must not:
- invent telemetry;
- change diagnosis scores;
- execute arbitrary remediation;
- bypass policy checks;
- receive secrets or raw sensitive payloads by default.

The deterministic diagnosis and policy layers remain authoritative.

## 9. Incident lifecycle

Suggested states:
- `observing`
- `suspected`
- `confirmed`
- `diagnosing`
- `diagnosed`
- `action_pending`
- `action_approved`
- `recovering`
- `verifying`
- `resolved`
- `reopened`
- `inconclusive`

A new anomaly should not automatically create a separate incident if it is plausibly part of an existing incident. Incident grouping should be conservative and preserve the underlying individual anomaly events.

Every incident has an append-only event timeline.

## 10. Recovery and policy engine

### 10.1 Modes

- Observe: no changes.
- Recommend: produce action proposal for human approval.
- Guarded: execute a narrow allowlisted action after all preconditions pass.

### 10.2 Policy checks

Before action:
- Is the target explicitly allowlisted?
- Is the service stateless and eligible?
- Is the action supported by the deployment adapter?
- Is the diagnosis evidence adequate for this policy?
- Is the service already recovering?
- Has the cooldown elapsed?
- Is the retry budget exhausted?
- Would the action affect a critical dependency or exceed blast-radius limits?
- Is the executor healthy and authorized?
- Is there a maintenance/deployment freeze?

If any required check fails, do not act.

### 10.3 Restricted executor

The diagnosis service should not possess unrestricted Docker/Kubernetes credentials.

For Docker v1:
- Keep executor isolated from ingestion and dashboard.
- Expose a narrow internal API with typed operations.
- Validate immutable workload identifiers and explicit allowlists.
- Do not accept arbitrary Docker API paths, shell commands, bind mounts or image definitions.
- Authenticate and authorize every request.
- Log caller, policy, target, arguments, result and timestamps.
- Consider a Docker socket proxy or host-level helper with a strict endpoint allowlist; review its threat model.
- Do not assume mounting the Docker socket read-only makes Docker API operations read-only. Docker daemon control is highly privileged.

### 10.4 Recovery verification

After an action:
1. Confirm the action completed.
2. Wait for startup/readiness.
3. Check local service health.
4. Check black-box and dependency behaviour.
5. Compare error/latency/resource signals to pre-action state.
6. Require a stable verification window.
7. Mark recovered only if user-visible and service health criteria pass.
8. If verification fails, stop automatic retries and escalate unless a separately approved policy allows another attempt.

A process becoming alive is not equivalent to the application being healthy.

### 10.5 Fail-safe behaviour

- If diagnosis service is unavailable: collect and buffer; do not invent diagnosis.
- If telemetry is stale: mark state unknown, not healthy.
- If policy service is unavailable: deny actions.
- If dashboard is unavailable: local collection and approved local policy may continue.
- If executor is unavailable: no action; retain recommendation.
- If storage is unavailable: bounded local buffering; avoid unbounded disk growth.
- If FailGuard is removed: customer application must continue running.

## 11. CI/CD and release integration

Initial integration should be GitHub Actions-compatible but not hard-coded to GitHub.

CI stages:
1. Validate configuration and policy schema.
2. Verify telemetry/health-check configuration.
3. Start application in an isolated test environment where feasible.
4. Run smoke tests.
5. Optionally run a controlled fault experiment.
6. Export a machine-readable report.
7. Post-deployment, run health and canary verification.

Do not fail a build because an uncalibrated ML score crosses a threshold. CI gates must use deterministic, documented criteria initially.

Deployment verification:
- Compare canary and control cohorts where the platform supports it.
- Monitor error rate, latency and saturation.
- Provide a rollback recommendation or call a preconfigured rollback workflow only with explicit approval/policy.
- Do not claim CI can detect all production-only failures.

## 12. Fault experimentation framework

Use an isolated sample application and user-owned staging environments.

Fault scenarios:
- CPU saturation.
- Memory growth/leak.
- Artificial latency.
- Packet loss/network interruption where the environment permits.
- Process/container crash.
- HTTP error injection.
- Database connection exhaustion.
- Slow or unavailable dependency.
- Queue backlog.
- Multiple simultaneous faults.
- No-fault traffic surge control case.

Each experiment defines:
- Hypothesis and steady-state indicators.
- Target and blast radius.
- Fault duration and intensity.
- Abort conditions.
- Ground-truth injected fault.
- Expected detection and diagnosis.
- Cleanup and recovery.
- Result report.

Never run fault injection against production by default. Require explicit target confirmation and environment guardrails.

## 13. Storage and APIs

### 13.1 Storage separation

- Relational store: project configuration, service metadata, dependency graph versions, policies, incidents, actions and audit events.
- Time-series backend: metrics and derived time series.
- Trace/log backend: use a compatible backend or bounded retention strategy; avoid copying all raw logs into relational tables.
- Local buffer: bounded queue for collector/control-plane outages.

Choose storage through a prototype based on query needs, retention, operational complexity and resource overhead. PostgreSQL is suitable for metadata and incident state; it should not automatically be assumed to be the optimal high-volume metrics and traces store.

### 13.2 API domains

- Project/configuration API.
- Service inventory and graph API.
- OTLP ingestion endpoint.
- Prometheus scrape/remote-write integration as selected.
- Incident and diagnosis API.
- Policy validation and approval API.
- Executor action API (private, authenticated).
- Experiment orchestration API.
- Health/readiness API.

Use versioned schemas and idempotency keys for actions and event ingestion.

## 14. Security and privacy threat model

Threats:
- Compromised collector or application sending malicious telemetry.
- Dashboard/API compromise.
- Unauthorized recovery action.
- Docker daemon privilege escalation.
- Secrets or PII leaking through logs/traces.
- Cross-project data leakage.
- Malicious or malformed configuration.
- Supply-chain compromise of agents/images.

Controls:
- Least-privilege service identities.
- Network segmentation.
- TLS where traffic crosses trust boundaries.
- Authentication and authorization for all control APIs.
- Signed/versioned release artifacts and image pinning.
- Secret redaction and configurable retention.
- No arbitrary shell execution in the executor.
- Explicit audit logs.
- Secure defaults and documented upgrade path.
- Fuzz/validate config and telemetry parsers.
- Threat-model review before enabling auto-remediation.

## 15. Observability of FailGuard

FailGuard must monitor itself:
- Collector scrape/export health.
- Queue depth and dropped telemetry.
- Ingestion lag.
- Processing latency and worker backlog.
- Detector/diagnosis failures.
- Storage health and disk usage.
- Executor availability and rejected actions.
- Clock drift.
- Version and configuration drift.

Expose “monitoring coverage” separately from application health. An application with missing telemetry must not be shown as healthy merely because no anomaly was detected.

## 16. Initial technology recommendations

These are pragmatic defaults, not permanent constraints:
- CLI: TypeScript/Node.js if npm/npx distribution and developer ergonomics are prioritized; alternatively Python/Typer if a single-language Python toolchain is more valuable. Prototype packaging before locking this.
- Collector: upstream OpenTelemetry Collector distribution/configuration, with only necessary custom components.
- Core backend: Python/FastAPI is reasonable given the original code and ML ecosystem.
- Detection: Python, scikit-learn for Isolation Forest plus deterministic/statistical detectors.
- Database: PostgreSQL for configuration, incidents, policies and audit.
- Metrics/traces: integrate a proven compatible backend or select a storage component after load testing.
- Dashboard: React/Next.js or existing frontend preference; keep it separate from core correctness.
- Deployment: Docker Compose for v1.
- CI: GitHub Actions example first; generic CLI contract for other CI providers.

Do not add Redis, Kafka, Kubernetes, a vector database, an LLM, or a complex message bus unless a measured requirement justifies it.

## 17. Architecture decisions still requiring prototypes

1. Metrics storage: Prometheus-compatible backend vs alternative.
2. Collector packaging: bundled managed collector vs customer-owned collector.
3. Resource collection: host daemon vs Compose sidecar arrangement.
4. CLI language and distribution.
5. Trace retention and sampling requirements.
6. Candidate-ranking weights and calibration.
7. Minimum telemetry needed for each diagnosis class.
8. Restricted Docker executor design and security review.
9. Agent buffering and offline operation.
10. Resource overhead targets.

These are explicit architecture decision records (ADRs), not details Cursor should guess.

## 18. Research references

- Google SRE, Monitoring Distributed Systems: https://sre.google/sre-book/monitoring-distributed-systems/
- OpenTelemetry, Collector Architecture: https://opentelemetry.io/docs/collector/architecture/
- OpenTelemetry, HTTP semantic conventions: https://opentelemetry.io/docs/specs/semconv/http/
- OpenTelemetry, Database semantic conventions: https://opentelemetry.io/docs/specs/semconv/db/
- MicroRCA, IEEE/IFIP NOMS 2020: https://doi.org/10.1109/NOMS47738.2020.9110353
- Sage, ASPLOS 2021: https://research.google/pubs/sage-practical-scalable-ml-driven-performance-debugging-in-microservices/
- Ikram et al., NeurIPS 2022 causal discovery: https://proceedings.neurips.cc/paper_files/paper/2022/hash/c9fcd02e6445c7dfbad6986abee53d0d-Abstract.html
- Graph-based RCA, Journal of Systems and Software 2020: https://doi.org/10.1016/j.jss.2019.110432
- Isolation Forest, ICDM 2008: https://doi.org/10.1109/ICDM.2008.17
- Prometheus instrumentation: https://prometheus.io/docs/practices/instrumentation/
- Prometheus histograms: https://prometheus.io/docs/practices/histograms/
- Kubernetes probes: https://kubernetes.io/docs/concepts/workloads/pods/probes/
- Docker Engine security: https://docs.docker.com/engine/security/
- Google SRE Workbook, Canarying Releases: https://sre.google/workbook/canarying-releases/

---
This architecture is a proposed v1. It intentionally leaves measurable decisions open until prototypes and security review resolve them.
