"""Load CI and experiment configuration. Missing files fail closed."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI_PATH = Path(__file__).with_name("ci.yaml")
EXPERIMENT_PATH = Path(__file__).with_name("experiments.yaml")
REPORT_DIR = Path(__file__).with_name("reports")
STOP_PATH = REPORT_DIR / "experiment.stop"
LOCK_PATH = REPORT_DIR / "experiment.lock"


def load_yaml(path: Path) -> dict:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a mapping")
    return payload


def load_ci(path: Path | None = None) -> dict:
    config_path = path or Path(os.environ.get("FAILGUARD_CI_CONFIG", CI_PATH))
    payload = load_yaml(config_path)
    smoke = []
    for item in payload.get("smoke") or []:
        smoke.append(
            {
                "name": str(item.get("name") or item.get("url")),
                "url": str(item.get("url") or ""),
                "expect_status": int(item.get("expect_status") or 200),
                "block": bool(item.get("block", True)),
            }
        )
    verify = payload.get("verify") or {}
    return {
        "path": str(config_path),
        "failguard_url": str(payload.get("failguard_url") or "http://127.0.0.1:8090").rstrip("/"),
        "configs": [str(item) for item in payload.get("configs") or []],
        "smoke": smoke,
        "verify": {
            "require_failguard": bool(verify.get("require_failguard", True)),
            "services": [str(item) for item in verify.get("services") or []],
            "block_unhealthy": bool(verify.get("block_unhealthy", True)),
            "block_unknown_health": bool(verify.get("block_unknown_health", True)),
            "block_unknown_telemetry": bool(verify.get("block_unknown_telemetry", False)),
        },
    }


def load_experiments(path: Path | None = None) -> dict:
    config_path = path or Path(os.environ.get("FAILGUARD_EXPERIMENT_CONFIG", EXPERIMENT_PATH))
    payload = load_yaml(config_path)
    environment = str(payload.get("environment") or "")
    allowed_environments = [str(item) for item in payload.get("allowed_environments") or []]
    max_duration = payload.get("max_duration_seconds")
    return {
        "path": str(config_path),
        "enabled": bool(payload.get("enabled", False)),
        "environment": environment,
        "allowed_environments": allowed_environments,
        "allowed_targets": [str(item) for item in payload.get("allowed_targets") or []],
        "target": str(payload.get("target") or ""),
        "max_duration_seconds": None if max_duration is None else float(max_duration),
        "observe_seconds": float(payload.get("observe_seconds") or 35),
        "token_env": str(payload.get("token_env") or "FAILGUARD_EXPERIMENT_TOKEN"),
        "failguard_url": str(payload.get("failguard_url") or "http://127.0.0.1:8090").rstrip("/"),
        "scenarios_dir": str(payload.get("scenarios_dir") or "reference-app/scenarios"),
        "compose_dir": str(payload.get("compose_dir") or "reference-app"),
        "control": {str(key): str(value) for key, value in (payload.get("control") or {}).items()},
        "business": {str(key): str(value) for key, value in (payload.get("business") or {}).items()},
    }


def resolve_repo_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path
