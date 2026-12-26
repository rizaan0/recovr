# Connect a Compose application

Phase 2 monitoring is separate from the reference application.

1. Start the reference Compose project.
2. Start the collector from `failguard/`:

```powershell
docker compose up -d
```

3. Point each service at the collector:

```text
OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:4318
```

4. Start the query API from the repository root:

```powershell
python -m failguard serve
```

Recovery stays in observe mode unless `failguard/recovery.yaml` is changed. To execute an approved restart, start the restricted executor in a second terminal with the same token:

```powershell
$env:FAILGUARD_EXECUTOR_TOKEN = "local-dev-token"
python -m failguard executor
```

5. Check integrations:

```powershell
python -m failguard doctor
```

CI systems can use the same commands on any provider:

```powershell
python -m failguard ci validate
python -m failguard ci smoke
python -m failguard ci verify
```

Each command prints JSON and exits `0` on success or `1` on a blocking failure. Configure smoke endpoints and blocking health checks in `failguard/ci.yaml`.

Fault experiments stay disabled in `failguard/experiments.yaml`. After enabling a test target, run:

```powershell
python -m failguard experiment run cpu-alpha --confirm
python -m failguard experiment stop
python -m failguard experiment report
```

The HTTP equivalents are `GET /v1/ci/validate`, `GET /v1/ci/smoke`, `GET /v1/ci/verify`, `POST /v1/experiments/run`, and `POST /v1/experiments/stop`. Experiment API calls require `FAILGUARD_EXPERIMENT_TOKEN`.

The query API listens on `http://127.0.0.1:8090`.

- `GET /v1/services/{service}/metrics/http.server.request.count`
- `GET /v1/services/{service}/metrics/http.server.request.duration`
- `GET /v1/services/{service}/resources`
- `GET /v1/services/{service}/health`
- `GET /v1/traces/{trace_id}`
- `GET /v1/traces/{trace_id}/analysis`
- `GET /v1/graph`
- `GET /v1/context`
- `POST /v1/diagnose`
- `GET /v1/diagnoses`
- `GET /v1/diagnoses/latest`
- `GET /v1/incidents`
- `GET /v1/incidents/{id}`
- `POST /v1/incidents/{id}/acknowledge`
- `POST /v1/incidents/{id}/resolve`
- `GET /v1/recovery`
- `POST /v1/recovery/request`
- `POST /v1/recovery/actions/{id}/approve`
- `POST /v1/recovery/actions/{id}/reject`
- `GET /v1/ci/validate`
- `GET /v1/ci/smoke`
- `GET /v1/ci/verify`
- `GET /v1/experiments`
- `POST /v1/experiments/run`
- `POST /v1/experiments/stop`
- `GET /` dashboard

A metric or resource that has not been observed is `unknown`, not zero.
