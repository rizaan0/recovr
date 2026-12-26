from failguard.incidents import IncidentBook, group_anomalies


GRAPH = {
    "nodes": [
        {"id": "gateway", "kind": "service"},
        {"id": "alpha", "kind": "service"},
        {"id": "beta", "kind": "service"},
        {"id": "gamma", "kind": "service"},
        {"id": "refdb", "kind": "database"},
    ],
    "edges": [
        {"source": "gateway", "target": "alpha", "status": "observed"},
        {"source": "gateway", "target": "gamma", "status": "observed"},
        {"source": "alpha", "target": "beta", "status": "observed"},
        {"source": "beta", "target": "refdb", "status": "observed"},
        {"source": "gamma", "target": "refdb", "status": "observed"},
    ],
}


def _anomaly(event_id: int, service: str, signal: str) -> dict:
    return {
        "id": event_id,
        "service": service,
        "signal": signal,
        "reason": f"{service} {signal}",
        "start_time": 10.0,
        "end_time": None,
    }


class FakeStore:
    def __init__(self) -> None:
        self.health = {
            "gateway": {"status": "up", "check": "http"},
            "alpha": {"status": "up", "check": "http"},
            "beta": {"status": "up", "check": "http"},
            "gamma": {"status": "up", "check": "http"},
        }
        self.resources = {name: {"status": "ok"} for name in self.health}

    def recent_spans(self):
        return []

    def health_for(self, service: str):
        return self.health.get(service, {"status": "unknown"})

    def resource(self, service: str):
        return self.resources.get(service, {"status": "unknown"})

    def metric(self, service: str, name: str):
        return {"service": service, "name": name, "status": "ok", "value": 10}

    def metric_points(self, service: str, name: str):
        now = 100.0
        if name.endswith("duration"):
            return [
                {"count": 10, "sum": 100.0, "ingestion_time": now - 2},
                {"count": 20, "sum": 200.0, "ingestion_time": now},
            ]
        return [
            {"value": 10, "ingestion_time": now - 2},
            {"value": 20, "ingestion_time": now},
        ]

    def services(self):
        return sorted(self.health)


class FakeEngine:
    def __init__(self, open_anomalies: list[dict], coverage: dict | None = None) -> None:
        self.open = open_anomalies
        self.config = {"window_seconds": 15, "min_requests": 3}
        self.coverage = coverage or {
            name: {"status": "healthy", "telemetry": "ok"} for name in ("gateway", "alpha", "beta", "gamma")
        }

    def state(self):
        return {"open": self.open, "coverage": self.coverage}

    def recent(self):
        return list(self.open)


def test_latency_path_groups_into_one_incident():
    groups = group_anomalies(
        [_anomaly(1, "gateway", "latency_ms"), _anomaly(2, "alpha", "latency_ms"), _anomaly(3, "beta", "latency_ms")],
        GRAPH,
    )
    assert len(groups) == 1
    assert {event["service"] for event in groups[0]} == {"gateway", "alpha", "beta"}


def test_concurrent_independent_faults_stay_two_incidents():
    groups = group_anomalies(
        [
            _anomaly(1, "beta", "error_rate"),
            _anomaly(2, "alpha", "error_rate"),
            _anomaly(3, "gateway", "error_rate"),
            _anomaly(4, "gamma", "cpu_percent"),
        ],
        GRAPH,
    )
    services = [sorted({event["service"] for event in group}) for group in groups]
    assert len(groups) == 2
    assert ["gamma"] in services
    assert ["alpha", "beta", "gateway"] in services


def test_shared_database_clients_merge():
    groups = group_anomalies(
        [
            _anomaly(1, "beta", "latency_ms"),
            _anomaly(2, "gamma", "latency_ms"),
            _anomaly(3, "alpha", "latency_ms"),
            _anomaly(4, "gateway", "latency_ms"),
        ],
        GRAPH,
    )
    assert len(groups) == 1


def test_incident_requests_diagnosis_and_can_be_acknowledged(monkeypatch):
    monkeypatch.setattr(
        "failguard.incidents.investigate_store",
        lambda *args, **kwargs: {"status": "diagnosed", "causes": [{"node": "beta"}], "affected_services": ["gateway", "alpha"]},
    )
    book = IncidentBook()
    engine = FakeEngine([_anomaly(1, "beta", "latency_ms")])
    book.sync(FakeStore(), engine, now=20.0)
    incidents = book.list()
    assert len(incidents) == 1
    assert incidents[0]["diagnosis"]["causes"][0]["node"] == "beta"
    acknowledged = book.acknowledge(incidents[0]["id"], now=21.0)
    assert acknowledged["status"] == "acknowledged"


def test_missing_telemetry_does_not_resolve(monkeypatch):
    monkeypatch.setattr("failguard.incidents.investigate_store", lambda *args, **kwargs: {"status": "inconclusive", "causes": []})
    book = IncidentBook()
    store = FakeStore()
    engine = FakeEngine([_anomaly(1, "beta", "health")])
    book.sync(store, engine, now=20.0)
    engine.open = []
    engine.coverage["beta"] = {"status": "unknown", "telemetry": "unknown"}
    store.resources["beta"] = {"status": "unknown"}
    book.sync(store, engine, now=21.0)
    book.sync(store, engine, now=30.0)
    incident = book.list()[0]
    assert incident["status"] == "recovering"
    assert incident["resolved_at"] is None


def test_unknown_latency_does_not_resolve(monkeypatch):
    monkeypatch.setattr("failguard.incidents.investigate_store", lambda *args, **kwargs: {"status": "diagnosed", "causes": [{"node": "beta"}]})
    book = IncidentBook()
    store = FakeStore()
    engine = FakeEngine([_anomaly(1, "beta", "latency_ms")])
    book.sync(store, engine, now=20.0)
    engine.open = []
    store.metric_points = lambda service, name: []
    book.sync(store, engine, now=21.0)
    book.sync(store, engine, now=30.0)
    incident = book.list()[0]
    assert incident["status"] == "recovering"
    assert incident["resolved_at"] is None


def test_recovery_resolves_after_healthy_verification(monkeypatch):
    monkeypatch.setattr("failguard.incidents.investigate_store", lambda *args, **kwargs: {"status": "diagnosed", "causes": [{"node": "beta"}]})
    book = IncidentBook()
    store = FakeStore()
    engine = FakeEngine([_anomaly(1, "beta", "latency_ms")])
    book.sync(store, engine, now=20.0)
    engine.open = []
    book.sync(store, engine, now=21.0)
    book.sync(store, engine, now=28.0)
    incident = book.list()[0]
    assert incident["status"] == "resolved"


def test_recurring_group_reopens_instead_of_duplicating(monkeypatch):
    monkeypatch.setattr("failguard.incidents.investigate_store", lambda *args, **kwargs: {"status": "diagnosed", "causes": [{"node": "beta"}]})
    book = IncidentBook()
    store = FakeStore()
    engine = FakeEngine([_anomaly(1, "beta", "latency_ms")])
    book.sync(store, engine, now=20.0)
    engine.open = []
    book.sync(store, engine, now=21.0)
    book.sync(store, engine, now=28.0)
    engine.open = [_anomaly(2, "beta", "latency_ms")]
    book.sync(store, engine, now=40.0)
    incidents = book.list()
    assert len(incidents) == 1
    assert incidents[0]["status"] == "reopened"
