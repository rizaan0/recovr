# FailGuard — Product Idea

**Status:** Research-backed product proposal  
**Document role:** Defines what FailGuard is, whom it serves, what it promises, and what is deliberately out of scope.

## 1. Product summary

FailGuard is a self-hosted, service-aware reliability and guarded-remediation system for software applications.

It continuously observes application and infrastructure behaviour, detects abnormal service behaviour, correlates symptoms across service dependencies, ranks likely root causes with supporting evidence, and recommends or performs explicitly permitted recovery actions. It is designed to work with existing applications rather than requiring developers to rewrite them.

**One-line positioning:** Understand what is failing, why it is probably failing, what is affected, and what safe action can be taken.

FailGuard is not intended to replace metrics backends, log platforms, distributed tracing systems, CI/CD platforms, or human incident responders. It consumes standard telemetry and adds service-aware diagnosis and policy-controlled remediation.

## 2. The problem

Monitoring systems can show that latency increased, errors appeared, memory grew, or a container became unhealthy. In a distributed application, several services can report symptoms during one incident. The service showing the largest symptom is not necessarily the service that initiated the incident.

For example, a slow payment dependency can cause order requests to wait, which can cause frontend requests to time out. Restarting every unhealthy component can increase load and worsen the incident.

Teams need to connect:
- Infrastructure signals: CPU, memory, network, sockets, process/container state.
- Application signals: request rate, latency distributions, errors, saturation, queue depth and health.
- Dependency evidence: service calls, database calls, messaging relationships and request traces.
- Change and incident context: deployments, configuration changes, restarts and known fault events.

FailGuard's value is the correlation and decision layer across these signals.

## 3. Target users and use cases

Primary users:
- Developers operating multi-service applications.
- Small engineering teams without a dedicated SRE team.
- Platform and DevOps engineers who want self-hosted diagnosis and controlled remediation.
- Teams running Docker Compose initially, with later support for Kubernetes and other environments.

Core use cases:
1. Discover and configure application services.
2. Monitor service and host/container health.
3. Detect resource and application-level anomalies.
4. Identify likely root causes versus downstream effects.
5. Explain diagnoses using traceable evidence.
6. Recommend safe remediation or execute pre-approved actions.
7. Verify recovery and retain an incident timeline.
8. Run controlled reliability experiments in non-production environments.
9. Integrate health checks into CI/CD and post-deployment verification.

## 4. Product principles

1. **Existing-app first:** FailGuard should attach to an existing application; it must not require the app to adopt a prescribed business architecture.
2. **Standards first:** Prefer OpenTelemetry and common protocols over proprietary instrumentation.
3. **Observe before acting:** Initial adoption starts in observe-only mode.
4. **Evidence over certainty theatre:** Show the evidence and uncertainty. Use “likely cause” rather than claiming proof where only correlation exists.
5. **Local resilience:** Monitoring and buffering should continue if the dashboard or central control plane is unavailable.
6. **Least privilege:** Collectors do not receive unrestricted infrastructure control merely to monitor.
7. **Safe defaults:** Databases and stateful services are not automatically restarted by default.
8. **Explainability:** Every incident and action records which signals, rules and policies influenced it.
9. **Measurable value:** Detection, diagnosis, false positives, recovery, overhead and data loss are benchmarked.
10. **No mandatory AI dependency:** Core detection, diagnosis and action policy must work without an LLM.

## 5. User adoption experience

A developer should be able to:

1. Install the FailGuard CLI or download a self-hosted release.
2. Run `failguard init` to inspect the repository and create a starter configuration.
3. Review detected services and explicitly confirm the service inventory and dependency hints.
4. Select an integration mode: OpenTelemetry endpoint, existing Prometheus-compatible metrics, Docker Compose integration, or supported host agent.
5. Configure health checks, service ownership, dependencies, environment labels and action permissions.
6. Run `failguard doctor` to validate connectivity, permissions, instrumentation and configuration.
7. Start in observe-only mode.
8. Inspect service health, dependency topology, anomalies and incidents in the local dashboard or CLI.
9. Enable recommendations, then selectively enable guarded actions for approved stateless services.
10. Add optional CI checks and controlled fault experiments to a staging pipeline.

Illustrative CLI surface (commands are proposed, not a final implementation contract):

```bash
failguard init
failguard doctor
failguard up
failguard status
failguard incidents
failguard explain <incident-id>
failguard policy validate
failguard experiment run <scenario>
failguard down
```

The CLI is an installer/configuration/operations interface. It is not the monitoring engine.

## 6. Core product capabilities

### 6.1 Monitoring

Retain the original FailGuard resource signals:
- CPU utilization and CPU trend/slope.
- Memory RSS, working set where available, and memory growth trend.
- Network bytes/packets and connection activity where available.
- Active sockets/connections where supported.
- Process/container health and restart history.
- Peer/dependency reachability and round-trip time.

Add application-level signals:
- Request traffic.
- Request latency distributions, including p50/p95/p99 where sample volume permits.
- Error rate and error class.
- In-flight requests and queue depth where instrumented.
- Dependency/client-call latency and failures.
- Database and messaging spans/metrics where supported.
- Synthetic black-box checks from outside the service.

Keep white-box telemetry (internal metrics/logs/traces) and black-box checks (user-visible endpoint/transaction checks) distinct. Both are necessary.

### 6.2 Anomaly detection

Use layered detection:
- Deterministic rules for explicit conditions and service-level objectives.
- Rolling baselines and trend/change detection for gradual degradation.
- Isolation Forest as an optional multivariate detector for resource and telemetry feature vectors, retained from the original project.
- Persistence/debounce windows to prevent one noisy sample from creating an incident.
- Per-service and per-workload baselines; avoid one global threshold for all services.

The detector produces an anomaly event with service, metric, time window, severity, baseline context and evidence. It does not itself declare a root cause or execute recovery.

### 6.3 Root-cause diagnosis

Build a time-versioned service dependency graph from:
- OpenTelemetry trace relationships.
- Observed network/service communication where available.
- User-declared dependencies and service metadata.
- Database, queue and external dependency spans.
- Deployment and configuration events.

For each incident:
1. Identify the user-visible symptom and affected services.
2. Find candidate origin services and dependency nodes.
3. Compare anomaly onset times and propagation direction.
4. Examine trace critical paths and client/server span durations.
5. Compare each candidate's own resource and application signals.
6. Check whether a recent deployment/configuration event is temporally relevant.
7. Rank candidates and produce an evidence-based explanation.
8. Return “insufficient evidence” or multiple candidates when appropriate.

A downstream service can itself have a separate fault. The system must support multiple root causes and overlapping incidents rather than forcing every symptom into one cause.

### 6.4 Recovery

Operating modes:
- `observe`: detect and diagnose only.
- `recommend`: propose an action and require approval.
- `guarded`: execute only policy-allowed actions.

Initial action types should be deliberately limited:
- Restart an explicitly allowlisted stateless workload through a restricted executor.
- Remove an unhealthy instance from traffic only where the deployment platform supports a safe readiness/traffic-control mechanism.
- Trigger a configured rollback workflow through a CI/CD integration only after explicit policy and approval.
- Notify an external system.

Do not initially implement arbitrary shell commands, automatic database restarts, automatic data repair, unconstrained scaling, or arbitrary code modification.

Every action requires preconditions, cooldown, retry limit, blast-radius check, audit record and post-action verification. A recovery is successful only if service-level behaviour improves and remains healthy for a configured verification window.

### 6.5 Dashboard and incident explanation

Dashboard views:
- Service map and dependency edges.
- Health and SLO overview.
- Resource and application metrics.
- Incident list and incident timeline.
- Candidate root causes and confidence/evidence.
- Affected downstream services.
- Recovery recommendations and action audit.
- Telemetry coverage and agent health.
- Configuration and policy status.

The dashboard is optional. CLI and local APIs must remain useful without it.

### 6.6 CI/CD and experimentation

CI/CD integration should validate:
- FailGuard configuration.
- Instrumentation and health-check reachability.
- Deployment smoke checks.
- Post-deployment health and canary signals.
- Optional staging-only fault experiments.

Do not make a generic CI pipeline claim to prove production reliability. CI validates a build and controlled environment; runtime monitoring evaluates the deployed system under real traffic.

Chaos experiments must be explicit, isolated, bounded, observable and abortable. Production experiments are out of scope for the first release.

## 7. Root-cause explanation contract

Every diagnosis response should contain:
- Incident identifier and time window.
- User-visible symptom.
- Affected service list.
- Ranked candidate cause(s).
- Confidence category and calibrated score only if calibration is validated.
- Evidence supporting each candidate.
- Evidence against or missing for each candidate.
- Dependency/trace path used.
- Alternative explanations.
- Recommended next step.
- Whether automated action is allowed by policy.

Confidence must not be presented as a probability unless the score is empirically calibrated against labeled incidents.

## 8. Scope and supported environments

### First release
- Single-host Docker Engine / Docker Compose integration.
- OpenTelemetry OTLP ingestion for application traces/metrics and supported logs.
- HTTP(S) black-box health checks.
- Host/container resource monitoring through a dedicated local collector.
- Local/self-hosted control plane and dashboard.
- Observe and recommend modes; guarded restart only for explicit allowlisted stateless containers.
- CI configuration validation and staging fault experiments.

### Later releases
- Kubernetes integration/operator.
- VM/host agents beyond the initial deployment model.
- More cloud-provider integrations.
- Additional language/framework auto-instrumentation recipes.
- More remediation integrations.

### Explicit non-goals
- Universal support for every hosting provider and deployment model in v1.
- Guaranteed diagnosis of every failure.
- Replacing a full observability backend.
- Arbitrary automatic code fixes.
- Automatic changes to databases or other stateful systems.
- Running destructive chaos experiments against production by default.
- Claiming formal causal proof from correlation alone.

## 9. Differentiation

FailGuard should not compete on “we show CPU and uptime.” Those are established capabilities in many tools.

Its intended differentiation is:
- Combines resource and application telemetry.
- Builds service dependency context.
- Separates symptoms from likely causes.
- Explains why a service is ranked as a candidate.
- Uses policy-controlled, dependency-aware remediation.
- Verifies whether an action actually restored user-visible health.
- Offers a self-hosted adoption path for teams that want to keep telemetry in their environment.

This differentiation must be validated by benchmarks against simpler baselines and existing observability workflows.

## 10. Success criteria

Do not declare product success based on a dashboard screenshot. Measure:
- Detection precision/recall by fault class.
- False-positive incidents per service-day.
- Root-cause top-1 and top-3 accuracy on labeled experiments.
- Time to detect and time to produce a useful diagnosis.
- Recovery success and recovery-induced incident rate.
- Resource overhead (CPU, memory, network, storage).
- Telemetry coverage and missing-data rate.
- Time and steps required for a new developer to install and configure.
- Behaviour when FailGuard components are unavailable.

Targets must be set after a baseline benchmark. Do not copy the original prototype's thresholds or reported performance as universal product guarantees.

## 11. Research basis and design implications

- **Google SRE, Monitoring Distributed Systems:** distinguish symptoms from causes; combine white-box and black-box monitoring; prioritize low-noise signals and the four golden signals. This supports keeping both internal telemetry and external checks.
- **OpenTelemetry:** provides vendor-neutral generation, collection and export of traces, metrics and logs. It is an integration standard, not a complete storage/visualization backend. This supports using OTLP as a common ingestion contract.
- **MicroRCA (NOMS 2020):** uses an attributed graph to model anomaly propagation and correlate application symptoms with resource utilization. It supports dependency-aware diagnosis without requiring all application code to be instrumented, but its reported benchmark results are workload-specific.
- **Sage (ASPLOS 2021):** combines RPC dependency modelling, causal Bayesian networks and counterfactual reasoning to identify performance contributors. It is a research reference, not a drop-in implementation requirement.
- **NeurIPS 2022 causal discovery work:** motivates localized/hierarchical causal discovery and intervention-aware analysis. It reinforces that causal diagnosis is a difficult, data-dependent problem.
- **Prometheus instrumentation guidance:** request count, errors and latency are key for online-serving services; counters, gauges and histograms must be used appropriately.
- **Kubernetes probe guidance:** liveness and readiness have different semantics; incorrect liveness checks can cause cascading failures. This supports conservative recovery.
- **Docker Engine security guidance:** Docker daemon access is highly privileged. A read-only socket mount is not a sufficient permission boundary. This supports a restricted executor and explicit threat model.
- **Google SRE canarying:** post-deployment evaluation against a control is safer than assuming tests cover all production defects.

## 12. Primary references

1. Google, *Site Reliability Engineering — Monitoring Distributed Systems*: https://sre.google/sre-book/monitoring-distributed-systems/
2. OpenTelemetry, *What is OpenTelemetry?*: https://opentelemetry.io/docs/what-is-opentelemetry/
3. OpenTelemetry, *Collector Architecture*: https://opentelemetry.io/docs/collector/architecture/
4. Gan et al., *Sage: Practical & Scalable ML-Driven Performance Debugging in Microservices*, ASPLOS 2021: https://research.google/pubs/sage-practical-scalable-ml-driven-performance-debugging-in-microservices/
5. *MicroRCA: Root Cause Localization of Performance Issues in Microservices*, IEEE/IFIP NOMS 2020, DOI: https://doi.org/10.1109/NOMS47738.2020.9110353
6. Ikram et al., *Root Cause Analysis of Failures in Microservices through Causal Discovery*, NeurIPS 2022: https://proceedings.neurips.cc/paper_files/paper/2022/hash/c9fcd02e6445c7dfbad6986abee53d0d-Abstract.html
7. *Graph-based root cause analysis for service-oriented and microservice architectures*, Journal of Systems and Software, 2020: https://doi.org/10.1016/j.jss.2019.110432
8. Liu, Ting and Zhou, *Isolation Forest*, ICDM 2008: https://doi.org/10.1109/ICDM.2008.17
9. Prometheus, *Instrumentation*: https://prometheus.io/docs/practices/instrumentation/
10. Prometheus, *Histograms and summaries*: https://prometheus.io/docs/practices/histograms/
11. Kubernetes, *Liveness, Readiness and Startup Probes*: https://kubernetes.io/docs/concepts/workloads/pods/probes/
12. Docker, *Engine security*: https://docs.docker.com/engine/security/
13. Google SRE Workbook, *Canarying Releases*: https://sre.google/workbook/canarying-releases/
14. OpenTelemetry, *HTTP semantic conventions*: https://opentelemetry.io/docs/specs/semconv/http/
15. OpenTelemetry, *Database semantic conventions*: https://opentelemetry.io/docs/specs/semconv/db/

---
This is a proposed product definition. Architecture and implementation decisions are specified in the companion documents and should be validated through prototypes and benchmarks.
