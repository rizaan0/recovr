"""Authorized, bounded fault experiments against a configured test application.

Scenario manifests are read only to inject a predefined fault and to score the
result. Detection and diagnosis still run without those labels.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import httpx
import yaml

from failguard.ci_config import LOCK_PATH, REPORT_DIR, STOP_PATH, load_experiments, resolve_repo_path

SAFE_ID = set("abcdefghijklmnopqrstuvwxyz0123456789-")
OBSERVED_ALIAS = {"refdb": "postgres"}
_run_lock = threading.Lock()
_active = False


class ExperimentError(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def authorize(config: dict, scenario_id: str, target: str | None, confirm: bool, token: str | None = None, require_token: bool = False) -> None:
    if not config["enabled"]:
        raise ExperimentError("experiments are disabled", 2)
    if config["environment"] == "production" or config["environment"] not in config["allowed_environments"]:
        raise ExperimentError("experiments are not allowed in this environment", 2)
    if config["max_duration_seconds"] is None or config["max_duration_seconds"] <= 0:
        raise ExperimentError("experiments require a duration limit", 2)
    chosen = target or config["target"]
    if chosen not in config["allowed_targets"]:
        raise ExperimentError(f"target {chosen!r} is not authorized", 2)
    if not confirm:
        raise ExperimentError("explicit confirmation is required", 2)
    if not scenario_id or any(char not in SAFE_ID for char in scenario_id):
        raise ExperimentError("invalid scenario id", 2)
    if require_token:
        expected = os.environ.get(config["token_env"], "")
        if not expected or token != expected:
            raise ExperimentError("experiment token is missing or invalid", 2)


def request_stop() -> dict:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    STOP_PATH.write_text("stop", encoding="utf-8")
    return {"ok": True, "stopped": True}


def latest_report() -> dict:
    path = REPORT_DIR / "phase8-experiments.json"
    if not path.exists():
        return {"ok": False, "report": None}
    import json

    return {"ok": True, "report": json.loads(path.read_text(encoding="utf-8"))}


def run_experiment(
    scenario_id: str,
    *,
    target: str | None = None,
    confirm: bool = False,
    token: str | None = None,
    require_token: bool = False,
    config: dict | None = None,
) -> dict:
    config = config or load_experiments()
    authorize(config, scenario_id, target, confirm, token, require_token)
    scenario = load_scenario(config, scenario_id)
    with _run_lock:
        global _active
        if _active or LOCK_PATH.exists():
            raise ExperimentError("another experiment is already running", 1)
        _active = True
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        LOCK_PATH.write_text(scenario_id, encoding="utf-8")
        if STOP_PATH.exists():
            STOP_PATH.unlink()
    started = time.time()
    result = {
        "scenario": scenario_id,
        "target": target or config["target"],
        "environment": config["environment"],
        "faults": scenario["actions"],
        "origins": scenario["origins"],
        "started_at": started,
        "ended_at": None,
        "aborted": False,
        "cleaned": False,
        "recovered": False,
        "detection": None,
        "diagnosis": None,
        "score": None,
    }
    try:
        apply_faults(config, scenario)
        observe_until = min(started + float(config["observe_seconds"]), started + float(config["max_duration_seconds"]))
        aborted = _observe(config, observe_until)
        result["aborted"] = aborted
        result["detection"] = _detection(config, scenario, started)
        result["diagnosis"] = _diagnosis(config)
        result["score"] = score(scenario, result["detection"], result["diagnosis"])
    finally:
        cleanup(config, scenario)
        result["cleaned"] = True
        result["recovered"] = recovered(config)
        result["ended_at"] = time.time()
        _release()
    if not result["recovered"]:
        result["ok"] = False
    else:
        result["ok"] = not result["aborted"]
    _write_scenario_result(result)
    return result


def run_suite(scenario_ids: list[str], **kwargs) -> dict:
    results = []
    for scenario_id in scenario_ids:
        results.append(run_experiment(scenario_id, **kwargs))
        _wait_healthy(kwargs.get("config") or load_experiments())
    report = summarize(results)
    write_report(report)
    return report


def load_scenario(config: dict, scenario_id: str) -> dict:
    path = resolve_repo_path(config["scenarios_dir"]) / f"{scenario_id}.yaml"
    if not path.exists():
        raise ExperimentError(f"unknown scenario {scenario_id}", 2)
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if str(payload.get("id")) != scenario_id:
        raise ExperimentError("scenario id does not match the manifest", 2)
    actions = list(payload.get("actions") or [])
    for action in actions:
        extra = set(action) - {"service", "fault", "database"}
        if extra:
            raise ExperimentError("scenario contains unsupported action fields", 2)
        service = action.get("service")
        if service and service not in config["control"]:
            raise ExperimentError(f"scenario targets unauthorized service {service}", 2)
        fault = action.get("fault") or {}
        if set(fault) - {"delay_ms", "http_errors", "cpu", "cpu_spin_ms", "memory_mb", "crash"}:
            raise ExperimentError("scenario contains unsupported fault fields", 2)
    return {
        "id": scenario_id,
        "origins": [str(item) for item in payload.get("origins") or []],
        "unaffected": [str(item) for item in payload.get("unaffected") or []],
        "actions": actions,
        "load_rps": float(payload.get("load_rps") or 1),
    }


def apply_faults(config: dict, scenario: dict) -> None:
    for action in scenario["actions"]:
        if "service" in action:
            service = str(action["service"])
            url = config["control"].get(service)
            if not url:
                raise ExperimentError(f"no control endpoint for {service}", 2)
            try:
                httpx.post(f"{url.rstrip('/')}/faults", json=dict(action.get("fault") or {}), timeout=3)
            except httpx.HTTPError:
                if not (action.get("fault") or {}).get("crash"):
                    raise
        database = action.get("database") or {}
        if database:
            _apply_database(config, database)


def cleanup(config: dict, scenario: dict | None = None) -> None:
    for url in config["control"].values():
        try:
            httpx.delete(f"{url.rstrip('/')}/faults", timeout=2)
        except httpx.HTTPError:
            pass
    _reset_database(config)
    compose_dir = resolve_repo_path(config["compose_dir"])
    services = sorted({str(action["service"]) for action in (scenario or {}).get("actions") or [] if action.get("service")})
    if not services:
        services = list(config["business"])
    for service in services:
        subprocess.run(
            ["docker", "compose", "start", service],
            cwd=compose_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    _wait_healthy(config)


def recovered(config: dict) -> bool:
    try:
        _wait_healthy(config, timeout=20)
    except ExperimentError:
        return False
    try:
        response = httpx.get(f"{config['business']['gateway'].rstrip('/')}/work", timeout=5)
        return response.status_code == 200 and response.json().get("ok") is True
    except httpx.HTTPError:
        return False


def score(scenario: dict, detection: dict | None, diagnosis: dict | None) -> dict:
    origins = [_canonical(name) for name in scenario["origins"]]
    detected_services = [_canonical(name) for name in (detection or {}).get("services") or []]
    causes = [_canonical(name) for name in (diagnosis or {}).get("causes") or []]
    missed = [name for name in origins if name not in detected_services]
    incorrect = [name for name in causes[:1] if name not in origins]
    return {
        "detected": not missed and bool(origins),
        "diagnosed": bool(causes) and causes[0] in origins,
        "missed_faults": missed,
        "incorrect_services": incorrect,
        "top1": causes[0] if causes else None,
    }


def summarize(results: list[dict]) -> dict:
    detected = sum(1 for item in results if (item.get("score") or {}).get("detected"))
    diagnosed = sum(1 for item in results if (item.get("score") or {}).get("diagnosed"))
    missed = []
    incorrect = []
    for item in results:
        score_row = item.get("score") or {}
        missed.extend({"scenario": item["scenario"], "service": name} for name in score_row.get("missed_faults") or [])
        incorrect.extend({"scenario": item["scenario"], "service": name} for name in score_row.get("incorrect_services") or [])
    total = len(results)
    return {
        "ok": all(item.get("ok") and item.get("recovered") for item in results) and not missed and not incorrect,
        "experiments": results,
        "total": total,
        "detection_accuracy": None if total == 0 else round(detected / total, 3),
        "diagnosis_accuracy": None if total == 0 else round(diagnosed / total, 3),
        "missed_faults": missed,
        "incorrect_services": incorrect,
        "note": "Scores compare FailGuard output with scenario ground truth. Detection and diagnosis did not read those labels.",
    }


def write_report(report: dict) -> Path:
    import json

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / "phase8-experiments.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path


def _observe(config: dict, deadline: float) -> bool:
    gateway = config["business"]["gateway"].rstrip("/")
    while time.time() < deadline:
        if STOP_PATH.exists():
            return True
        try:
            httpx.get(f"{gateway}/work", timeout=5)
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    return STOP_PATH.exists()


def _detection(config: dict, scenario: dict, started: float) -> dict:
    try:
        payload = httpx.get(f"{config['failguard_url']}/v1/anomalies", timeout=3).json()
    except httpx.HTTPError:
        return {"services": [], "events": []}
    events = []
    for event in (payload.get("anomalies") or []) + (payload.get("open") or []):
        if event.get("start_time") is not None and event["start_time"] >= started - 1:
            events.append(event)
    services = sorted({str(event.get("service")) for event in events if event.get("service")})
    return {"services": services, "events": [{"service": event.get("service"), "signal": event.get("signal")} for event in events]}


def _diagnosis(config: dict) -> dict:
    try:
        payload = httpx.post(f"{config['failguard_url']}/v1/diagnose", timeout=8).json()
    except httpx.HTTPError:
        return {"status": "unknown", "causes": []}
    return {
        "status": payload.get("status"),
        "causes": [item.get("node") for item in payload.get("causes") or []],
        "affected_services": payload.get("affected_services") or [],
    }


def _wait_healthy(config: dict, timeout: float = 40) -> None:
    deadline = time.time() + timeout
    pending = set(config["business"])
    while time.time() < deadline and pending:
        for service in list(pending):
            try:
                response = httpx.get(f"{config['business'][service].rstrip('/')}/live", timeout=1)
                if response.status_code == 200:
                    pending.discard(service)
            except httpx.HTTPError:
                pass
        if pending:
            time.sleep(0.4)
    if pending:
        raise ExperimentError(f"services did not recover: {sorted(pending)}")


def _apply_database(config: dict, database: dict) -> None:
    if "query_delay_ms" in database:
        _psql(config, f"UPDATE ref_fault SET query_delay_ms = {int(database['query_delay_ms'])} WHERE id = 1")
    if database.get("exhaust_connections") is True:
        _psql(config, "ALTER USER refapp CONNECTION LIMIT 0")
    extra = set(database) - {"query_delay_ms", "exhaust_connections"}
    if extra:
        raise ExperimentError("scenario contains unsupported database fields", 2)


def _reset_database(config: dict) -> None:
    try:
        _psql(config, "ALTER USER refapp CONNECTION LIMIT -1")
        _psql(config, "UPDATE ref_fault SET query_delay_ms = 0 WHERE id = 1")
    except Exception:
        return


def _psql(config: dict, sql: str) -> None:
    compose_dir = resolve_repo_path(config["compose_dir"])
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "ref", "-d", "ref", "-v", "ON_ERROR_STOP=1", "-c", sql],
        cwd=compose_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ExperimentError(result.stderr.strip() or "database cleanup failed")


def _canonical(name: str) -> str:
    return OBSERVED_ALIAS.get(name, name)


def _write_scenario_result(result: dict) -> None:
    current = latest_report().get("report") or {"experiments": []}
    experiments = [item for item in current.get("experiments") or [] if item.get("scenario") != result["scenario"]]
    experiments.append(result)
    write_report(summarize(experiments))


def _release() -> None:
    global _active
    with _run_lock:
        _active = False
        if LOCK_PATH.exists():
            LOCK_PATH.unlink()
        if STOP_PATH.exists():
            STOP_PATH.unlink()
