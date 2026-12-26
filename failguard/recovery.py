"""Recommend and, when policy allows, execute guarded restarts.

Observe mode never executes. Diagnosis evidence and allowlists are required.
An anomaly score alone is never enough to act.
"""

from __future__ import annotations

import os
import threading
import time

import httpx

from failguard.health import TARGETS
from failguard.recovery_config import load_policy

STATEFUL_NAMES = {"postgres", "refdb"}


class RecoveryBook:
    def __init__(self, policy: dict | None = None) -> None:
        self.policy = policy or load_policy()
        self._lock = threading.Lock()
        self.actions: list[dict] = []
        self.audit: list[dict] = []
        self._next_id = 1
        self._failures: dict[int, int] = {}
        self._last_restart: dict[str, float] = {}
        self._busy = False

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "mode": self.policy["mode"],
                "allowlist": list(self.policy["allowlist"]),
                "cooldown_seconds": self.policy["cooldown_seconds"],
                "max_attempts": self.policy["max_attempts"],
                "actions": [dict(item) for item in self.actions],
                "audit": [dict(item) for item in self.audit],
            }

    def evaluate(self, incidents: list[dict], store, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for incident in incidents:
            if incident.get("status") == "resolved":
                continue
            proposal = propose(incident, store, self.policy)
            if proposal is None:
                continue
            with self._lock:
                existing = self._open_action(incident["id"], proposal["service"])
                action = existing if existing is not None else self._create(incident, proposal, now)
            if self.policy["mode"] == "guarded" and action["status"] == "pending":
                self._start_guarded(action["id"], store)

    def request(self, service: str, incidents: list[dict], store, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        incident = _matching_incident(service, incidents)
        diagnosis = (incident or {}).get("diagnosis") or {}
        proposal = {
            "service": service,
            "diagnosis_status": diagnosis.get("status"),
            "reason": f"restart requested for {service}",
        }
        with self._lock:
            action = self._create(incident or {"id": 0}, proposal, now)
            self._audit(now, action, "requested", proposal["reason"])
        blocked = self._policy_block(action, store, now, count_attempt=False)
        if blocked:
            with self._lock:
                action["status"] = "blocked"
                action["reason"] = blocked
                self._audit(now, action, "blocked", blocked)
                return dict(action)
        if self.policy["mode"] == "recommend":
            return dict(action)
        if self.policy["mode"] == "guarded":
            return self.execute(action["id"], store, now=now)
        with self._lock:
            action["status"] = "blocked"
            action["reason"] = "observe mode does not execute actions"
            self._audit(now, action, "blocked", action["reason"])
            return dict(action)

    def approve(self, action_id: int, store, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            action = self._get(action_id)
            if action is None:
                raise KeyError(action_id)
            if action["status"] not in {"pending", "observed"}:
                return dict(action)
            if self.policy["mode"] == "observe":
                action["status"] = "blocked"
                action["reason"] = "observe mode does not execute actions"
                self._audit(now, action, "blocked", action["reason"])
                return dict(action)
            action["status"] = "approved"
            action["approved_at"] = now
            self._audit(now, action, "approved", "developer approved restart")
        return self.execute(action_id, store, now=now)

    def reject(self, action_id: int, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            action = self._get(action_id)
            if action is None:
                raise KeyError(action_id)
            action["status"] = "rejected"
            action["reason"] = "developer rejected restart"
            self._audit(now, action, "rejected", action["reason"])
            return dict(action)

    def execute(self, action_id: int, store, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            action = self._get(action_id)
            if action is None:
                raise KeyError(action_id)
            blocked = self._policy_block(action, store, now, count_attempt=True)
            if blocked:
                action["status"] = "blocked"
                action["reason"] = blocked
                self._audit(now, action, "blocked", blocked)
                return dict(action)
            action["status"] = "executing"
            action["executed_at"] = now
            self._last_restart[action["service"]] = now
            self._audit(now, action, "executing", "restricted executor restart requested")
        result = _call_executor(self.policy, action["service"])
        verified = False
        reason = result.get("reason") or "restart completed"
        if result.get("ok"):
            verified = _verify(store, action["service"], float(self.policy["verification_seconds"]))
            reason = "health verification passed" if verified else "health verification failed"
        with self._lock:
            action = self._get(action_id)
            action["result"] = result
            action["verified"] = verified
            action["reason"] = reason
            action["status"] = "succeeded" if verified else "failed"
            if verified:
                self._failures[action["incident_id"]] = 0
            else:
                self._failures[action["incident_id"]] = self._failures.get(action["incident_id"], 0) + 1
            self._audit(time.time(), action, action["status"], reason)
            return dict(action)

    def _policy_block(self, action: dict, store, now: float, count_attempt: bool) -> str | None:
        service = action["service"]
        if self.policy["mode"] == "observe":
            return "observe mode does not execute actions"
        if service in STATEFUL_NAMES or _kind(self.policy, service) != "stateless":
            return f"{service} is stateful and cannot be restarted"
        if service not in self.policy["allowlist"]:
            return f"{service} is not allowlisted"
        if action.get("diagnosis_status") != "diagnosed":
            return "diagnosis evidence is insufficient"
        health = store.health_for(service)
        if health.get("status") != "down":
            return f"{service} is not unhealthy"
        if count_attempt or action["incident_id"]:
            failures = self._failures.get(action["incident_id"], 0)
            if failures >= int(self.policy["max_attempts"]):
                return "retry budget exhausted"
        last = self._last_restart.get(service)
        if last is not None and now - last < float(self.policy["cooldown_seconds"]):
            return "cooldown has not elapsed"
        return None

    def _start_guarded(self, action_id: int, store) -> None:
        with self._lock:
            if self._busy:
                return
            self._busy = True

        def run() -> None:
            try:
                self.execute(action_id, store)
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=run, name="failguard-recovery", daemon=True).start()

    def _create(self, incident: dict, proposal: dict, now: float) -> dict:
        status = "observed" if self.policy["mode"] == "observe" else "pending"
        action = {
            "id": self._next_id,
            "incident_id": incident.get("id") or 0,
            "service": proposal["service"],
            "action": "restart",
            "status": status,
            "reason": proposal["reason"],
            "diagnosis_status": proposal.get("diagnosis_status"),
            "created_at": now,
            "approved_at": None,
            "executed_at": None,
            "verified": False,
            "result": None,
        }
        self._next_id += 1
        self.actions.append(action)
        self._audit(now, action, "recommended", proposal["reason"])
        return action

    def _open_action(self, incident_id: int, service: str) -> dict | None:
        for action in self.actions:
            if (
                action["incident_id"] == incident_id
                and action["service"] == service
                and action["status"] in {"observed", "pending", "approved", "executing"}
            ):
                return action
        return None

    def _get(self, action_id: int) -> dict | None:
        for action in self.actions:
            if action["id"] == action_id:
                return action
        return None

    def _audit(self, now: float, action: dict, event: str, reason: str) -> None:
        self.audit.append(
            {
                "at": now,
                "action_id": action["id"],
                "incident_id": action["incident_id"],
                "service": action["service"],
                "event": event,
                "reason": reason,
            }
        )


def propose(incident: dict, store, policy: dict) -> dict | None:
    diagnosis = incident.get("diagnosis") or {}
    if diagnosis.get("status") != "diagnosed":
        return None
    causes = diagnosis.get("causes") or []
    if not causes:
        return None
    service = causes[0].get("node")
    if not service or service in STATEFUL_NAMES:
        return None
    if service not in policy["allowlist"]:
        return None
    if _kind(policy, service) != "stateless":
        return None
    if store.health_for(service).get("status") != "down":
        return None
    return {
        "service": service,
        "diagnosis_status": diagnosis.get("status"),
        "reason": f"{service} is the diagnosed cause and health is down",
    }


def _kind(policy: dict, service: str) -> str:
    if service in STATEFUL_NAMES:
        return "stateful"
    return str((policy["services"].get(service) or {}).get("kind") or "stateful")


def _matching_incident(service: str, incidents: list[dict]) -> dict | None:
    for incident in incidents:
        if incident.get("status") == "resolved":
            continue
        diagnosis = incident.get("diagnosis") or {}
        causes = diagnosis.get("causes") or []
        if diagnosis.get("status") == "diagnosed" and causes and causes[0].get("node") == service:
            return incident
    return None


def _call_executor(policy: dict, service: str) -> dict:
    token = os.environ.get("FAILGUARD_EXECUTOR_TOKEN", "")
    if not token:
        return {"ok": False, "reason": "executor token is missing"}
    try:
        response = httpx.post(
            f"{policy['executor_url'].rstrip('/')}/v1/restart",
            json={"service": service, "action": "restart"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
    except httpx.HTTPError:
        return {"ok": False, "reason": "executor unavailable"}
    if response.status_code >= 400:
        detail = response.text
        try:
            payload = response.json()
            detail = payload.get("detail", detail)
        except ValueError:
            pass
        return {"ok": False, "reason": str(detail)}
    return {"ok": True, **response.json()}


def _verify(store, service: str, window_s: float) -> bool:
    deadline = time.time() + window_s
    healthy_since = None
    hold = min(2.0, window_s)
    while time.time() < deadline:
        if _healthy(store, service):
            healthy_since = healthy_since or time.time()
            if time.time() - healthy_since >= hold:
                return True
        else:
            healthy_since = None
        time.sleep(0.2)
    return _healthy(store, service)


def _healthy(store, service: str) -> bool:
    url = TARGETS.get(service)
    if url:
        try:
            live = httpx.get(url, timeout=1)
            ready = httpx.get(url.replace("/live", "/ready"), timeout=1)
            if live.status_code == 200 and ready.status_code == 200:
                return True
            if live.status_code != 200 or ready.status_code != 200:
                return False
        except httpx.HTTPError:
            if store.health_for(service).get("status") != "up":
                return False
    return store.health_for(service).get("status") == "up"
