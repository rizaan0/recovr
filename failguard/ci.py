"""Deterministic CI validation, smoke checks, and post-deployment verification."""

from __future__ import annotations

from failguard.ci_config import load_ci, load_experiments, load_yaml, resolve_repo_path
from failguard.recovery_config import load_policy

import httpx


def validate(ci: dict | None = None, experiments: dict | None = None) -> dict:
    ci = ci or load_ci()
    experiments = experiments or load_experiments()
    checks = []
    checks.extend(_validate_configs(ci))
    checks.extend(_validate_smoke_config(ci))
    checks.extend(_validate_recovery())
    checks.extend(_validate_experiments(experiments))
    return _result("validate", checks)


def smoke(ci: dict | None = None) -> dict:
    ci = ci or load_ci()
    checks = [_probe(item) for item in ci["smoke"]]
    return _result("smoke", checks)


def verify(ci: dict | None = None) -> dict:
    ci = ci or load_ci()
    checks = [_probe(item) for item in ci["smoke"]]
    settings = ci["verify"]
    if settings["require_failguard"]:
        checks.append(_failguard_self(ci["failguard_url"]))
        checks.extend(_failguard_services(ci["failguard_url"], settings))
    return _result("verify", checks)


def _validate_configs(ci: dict) -> list[dict]:
    checks = []
    if not ci["configs"]:
        checks.append(_check("configs", False, True, "no configuration files listed"))
        return checks
    for item in ci["configs"]:
        path = resolve_repo_path(item)
        if not path.exists():
            checks.append(_check(item, False, True, "configuration file is missing"))
            continue
        try:
            load_yaml(path)
            checks.append(_check(item, True, True, "configuration parsed"))
        except Exception as error:
            checks.append(_check(item, False, True, str(error)))
    return checks


def _validate_smoke_config(ci: dict) -> list[dict]:
    checks = []
    if not ci["smoke"]:
        checks.append(_check("smoke", False, True, "no smoke checks configured"))
    for item in ci["smoke"]:
        url = item["url"]
        ok = url.startswith("http://") or url.startswith("https://")
        checks.append(_check(item["name"], ok, True, "smoke URL is configured" if ok else "smoke URL must be http or https"))
    return checks


def _validate_recovery() -> list[dict]:
    policy = load_policy()
    mode_ok = policy["mode"] in {"observe", "recommend", "guarded"}
    return [
        _check("recovery.mode", mode_ok, True, f"recovery mode is {policy['mode']}"),
        _check("recovery.allowlist", True, False, f"restart allowlist has {len(policy['allowlist'])} entries"),
    ]


def _validate_experiments(experiments: dict) -> list[dict]:
    checks = []
    environment = experiments["environment"]
    if environment == "production" or "production" in experiments["allowed_environments"]:
        checks.append(_check("experiments.environment", False, True, "production experiments are not allowed"))
    elif environment not in experiments["allowed_environments"]:
        checks.append(_check("experiments.environment", False, True, f"environment {environment!r} is not allowed"))
    else:
        checks.append(_check("experiments.environment", True, True, f"environment is {environment}"))
    duration = experiments["max_duration_seconds"]
    if duration is None or duration <= 0:
        checks.append(_check("experiments.max_duration_seconds", False, True, "experiments require a duration limit"))
    else:
        checks.append(_check("experiments.max_duration_seconds", True, True, f"duration limit is {duration}s"))
    if experiments["enabled"] and not experiments["allowed_targets"]:
        checks.append(_check("experiments.allowed_targets", False, True, "enabled experiments need an allowlisted target"))
    else:
        state = "enabled" if experiments["enabled"] else "disabled"
        checks.append(_check("experiments.enabled", True, False, f"experiments are {state}"))
    return checks


def _probe(item: dict) -> dict:
    try:
        response = httpx.get(item["url"], timeout=3)
        ok = response.status_code == item["expect_status"]
        detail = f"status {response.status_code}"
    except httpx.HTTPError as error:
        ok = False
        detail = str(error)
    return _check(item["name"], ok, item["block"], detail)


def _failguard_self(base_url: str) -> dict:
    try:
        response = httpx.get(f"{base_url}/v1/self", timeout=3)
        ok = response.status_code == 200 and response.json().get("status") == "ok"
        return _check("failguard-self", ok, True, "FailGuard API is reachable" if ok else "FailGuard API check failed")
    except httpx.HTTPError as error:
        return _check("failguard-self", False, True, str(error))


def _failguard_services(base_url: str, settings: dict) -> list[dict]:
    checks = []
    for service in settings["services"]:
        try:
            health = httpx.get(f"{base_url}/v1/services/{service}/health", timeout=3).json()
            coverage = httpx.get(f"{base_url}/v1/coverage", timeout=3).json().get("coverage", {}).get(service, {})
        except httpx.HTTPError as error:
            checks.append(_check(f"{service}-health", False, True, str(error)))
            continue
        status = health.get("status", "unknown")
        if status == "up":
            checks.append(_check(f"{service}-health", True, settings["block_unhealthy"], "health is up"))
        elif status in {"unknown", "stale"}:
            checks.append(
                _check(
                    f"{service}-health",
                    False,
                    settings["block_unknown_health"],
                    f"health is {status}",
                )
            )
        else:
            checks.append(_check(f"{service}-health", False, settings["block_unhealthy"], f"health is {status}"))
        telemetry = coverage.get("telemetry", "unknown")
        if telemetry in {"unknown", "stale"}:
            checks.append(
                _check(
                    f"{service}-telemetry",
                    False,
                    settings["block_unknown_telemetry"],
                    f"telemetry is {telemetry}",
                )
            )
        else:
            checks.append(_check(f"{service}-telemetry", True, False, f"telemetry is {telemetry}"))
    return checks


def _check(name: str, ok: bool, block: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "block": block, "detail": detail}


def _result(kind: str, checks: list[dict]) -> dict:
    blocking = [item for item in checks if item["block"] and not item["ok"]]
    warnings = [item for item in checks if not item["block"] and not item["ok"]]
    return {
        "kind": kind,
        "ok": not blocking,
        "blocking_failures": len(blocking),
        "warnings": len(warnings),
        "checks": checks,
        "note": "A passing CI result is not proof that the application is completely reliable.",
    }
