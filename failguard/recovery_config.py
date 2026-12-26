"""Load the Phase 7 recovery policy. Missing files fail closed."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).with_name("recovery.yaml")


def load_policy(path: Path | None = None) -> dict:
    config_path = path or Path(os.environ.get("FAILGUARD_RECOVERY_CONFIG", CONFIG_PATH))
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    mode = str(payload.get("mode") or "observe")
    if mode not in {"observe", "recommend", "guarded"}:
        mode = "observe"
    services = {}
    for name, item in (payload.get("services") or {}).items():
        services[str(name)] = {"kind": str((item or {}).get("kind") or "stateful")}
    return {
        "mode": mode,
        "project": str(payload.get("project") or "failguard-ref"),
        "cooldown_seconds": float(payload.get("cooldown_seconds") or 60),
        "max_attempts": int(payload.get("max_attempts") or 1),
        "verification_seconds": float(payload.get("verification_seconds") or 8),
        "allowlist": [str(item) for item in payload.get("allowlist") or []],
        "services": services,
        "executor_url": str((payload.get("executor") or {}).get("url") or "http://127.0.0.1:8091"),
    }
