"""Phase 7 recovery policy tests. These do not talk to Docker."""

from __future__ import annotations

from failguard.executor import RestartRequest, restart_service
from failguard.recovery import RecoveryBook, propose
from failguard.recovery_config import load_policy


def _policy(**overrides) -> dict:
    policy = {
        "mode": "recommend",
        "project": "failguard-ref",
        "cooldown_seconds": 60,
        "max_attempts": 1,
        "verification_seconds": 0.4,
        "allowlist": ["beta"],
        "services": {
            "gateway": {"kind": "stateless"},
            "alpha": {"kind": "stateless"},
            "beta": {"kind": "stateless"},
            "gamma": {"kind": "stateless"},
            "postgres": {"kind": "stateful"},
        },
        "executor_url": "http://127.0.0.1:8091",
    }
    policy.update(overrides)
    return policy


class Store:
    def __init__(self, health: dict[str, str] | None = None) -> None:
        self.health = health or {
            "gateway": "up",
            "alpha": "up",
            "beta": "down",
            "gamma": "up",
        }

    def health_for(self, service: str) -> dict:
        return {"service": service, "status": self.health.get(service, "unknown")}


def _incident(service: str = "beta", status: str = "diagnosed") -> dict:
    return {
        "id": 7,
        "status": "open",
        "diagnosis": {"status": status, "causes": [{"node": service}] if status == "diagnosed" else []},
    }


def test_default_policy_is_observe_with_empty_allowlist():
    policy = load_policy()
    assert policy["mode"] == "observe"
    assert policy["allowlist"] == []
    assert policy["services"]["postgres"]["kind"] == "stateful"


def test_recommend_only_when_diagnosed_allowlisted_service_is_down():
    store = Store()
    assert propose(_incident(), store, _policy())["service"] == "beta"
    store.health["beta"] = "up"
    assert propose(_incident(), store, _policy()) is None
    store.health["beta"] = "down"
    assert propose(_incident(status="inconclusive"), store, _policy()) is None
    assert propose(_incident(), store, _policy(allowlist=[])) is None
    assert propose(_incident("refdb"), Store({"refdb": "down"}), _policy(allowlist=["refdb", "postgres"])) is None


def test_observe_mode_records_recommendation_and_blocks_approval(monkeypatch):
    monkeypatch.setattr("failguard.recovery._healthy", lambda store, service: store.health_for(service)["status"] == "up")
    book = RecoveryBook(_policy(mode="observe"))
    store = Store()
    book.evaluate([_incident()], store, now=10)
    action = book.snapshot()["actions"][0]
    assert action["status"] == "observed"
    blocked = book.approve(action["id"], store, now=11)
    assert blocked["status"] == "blocked"
    assert "observe mode" in blocked["reason"]
    assert any(item["event"] == "recommended" for item in book.snapshot()["audit"])


def test_approved_restart_succeeds_only_after_health_verification(monkeypatch):
    store = Store()

    def fake_executor(policy, service):
        store.health[service] = "up"
        return {"ok": True, "service": service}

    monkeypatch.setattr("failguard.recovery._call_executor", fake_executor)
    monkeypatch.setattr("failguard.recovery._healthy", lambda current, service: current.health_for(service)["status"] == "up")
    book = RecoveryBook(_policy())
    book.evaluate([_incident()], store, now=10)
    action = book.snapshot()["actions"][0]
    assert action["status"] == "pending"
    result = book.approve(action["id"], store, now=11)
    assert result["status"] == "succeeded"
    assert result["verified"] is True
    events = [item["event"] for item in book.snapshot()["audit"]]
    assert events == ["recommended", "approved", "executing", "succeeded"]


def test_failed_verification_does_not_mark_success(monkeypatch):
    monkeypatch.setattr("failguard.recovery._call_executor", lambda policy, service: {"ok": True, "service": service})
    monkeypatch.setattr("failguard.recovery._healthy", lambda store, service: False)
    book = RecoveryBook(_policy())
    store = Store()
    book.evaluate([_incident()], store, now=10)
    result = book.approve(book.snapshot()["actions"][0]["id"], store, now=11)
    assert result["status"] == "failed"
    assert result["verified"] is False
    assert "health verification failed" in result["reason"]


def test_unauthorized_and_database_restarts_are_blocked(monkeypatch):
    monkeypatch.setattr("failguard.recovery._call_executor", lambda policy, service: {"ok": True})
    book = RecoveryBook(_policy())
    store = Store({"gateway": "down", "beta": "down", "postgres": "down"})
    gateway = book.request("gateway", [_incident("gateway")], store, now=10)
    database = book.request("postgres", [_incident("postgres")], store, now=11)
    assert gateway["status"] == "blocked"
    assert "not allowlisted" in gateway["reason"]
    assert database["status"] == "blocked"
    assert "stateful" in database["reason"]


def test_retry_budget_and_cooldown_block_repeat_restarts(monkeypatch):
    store = Store()
    monkeypatch.setattr("failguard.recovery._call_executor", lambda policy, service: {"ok": False, "reason": "executor unavailable"})
    monkeypatch.setattr("failguard.recovery._healthy", lambda current, service: False)
    book = RecoveryBook(_policy())
    book.evaluate([_incident()], store, now=10)
    first = book.approve(book.snapshot()["actions"][0]["id"], store, now=11)
    assert first["status"] == "failed"
    retry = book.request("beta", [_incident()], store, now=12)
    assert retry["status"] == "blocked"
    assert "retry budget exhausted" in retry["reason"]

    store.health["beta"] = "up"
    monkeypatch.setattr("failguard.recovery._call_executor", lambda policy, service: {"ok": True, "service": service})
    monkeypatch.setattr("failguard.recovery._healthy", lambda current, service: current.health_for(service)["status"] == "up")
    book = RecoveryBook(_policy())
    store.health["beta"] = "down"
    book.evaluate([_incident()], store, now=20)
    store_up = store

    def succeed(policy, service):
        store_up.health[service] = "up"
        return {"ok": True, "service": service}

    monkeypatch.setattr("failguard.recovery._call_executor", succeed)
    succeeded = book.approve(book.snapshot()["actions"][0]["id"], store, now=21)
    assert succeeded["status"] == "succeeded"
    store.health["beta"] = "down"
    later = _incident()
    later["id"] = 8
    cooled = book.request("beta", [later], store, now=22)
    assert cooled["status"] == "blocked"
    assert "cooldown" in cooled["reason"]


def test_executor_unavailable_records_failure(monkeypatch):
    monkeypatch.setattr("failguard.recovery._call_executor", lambda policy, service: {"ok": False, "reason": "executor unavailable"})
    book = RecoveryBook(_policy())
    store = Store()
    book.evaluate([_incident()], store, now=10)
    result = book.approve(book.snapshot()["actions"][0]["id"], store, now=11)
    assert result["status"] == "failed"
    assert result["reason"] == "executor unavailable"


def test_executor_rejects_unknown_shell_and_stateful_targets(monkeypatch):
    monkeypatch.setenv("FAILGUARD_RECOVERY_CONFIG", "")
    monkeypatch.setattr(
        "failguard.executor.load_policy",
        lambda: _policy(allowlist=["beta"]),
    )
    assert restart_service("gateway")["ok"] is False
    assert "not allowlisted" in restart_service("gateway")["reason"]
    assert restart_service("postgres")["ok"] is False
    assert "stateful" in restart_service("postgres")["reason"]
    try:
        RestartRequest(service="beta", action="restart", command="rm -rf /")
        raise AssertionError("extra executor fields must be rejected")
    except Exception as error:
        assert "command" in str(error) or "extra" in str(error).lower()
