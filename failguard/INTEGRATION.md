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

5. Check integrations:

```powershell
python -m failguard doctor
```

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

A metric or resource that has not been observed is `unknown`, not zero.
