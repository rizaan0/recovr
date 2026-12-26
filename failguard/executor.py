"""Restricted restart executor. It accepts only an allowlisted Compose service name."""

from __future__ import annotations

import os
import subprocess

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from failguard.recovery_config import load_policy

app = FastAPI()
STATEFUL_NAMES = {"postgres", "refdb"}


class RestartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str
    action: str = "restart"


def _token() -> str:
    return os.environ.get("FAILGUARD_EXECUTOR_TOKEN", "")


def _authorize(authorization: str | None) -> None:
    expected = _token()
    if not expected or authorization != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail="executor unauthorized")


def resolve_container(project: str, service: str) -> str | None:
    listed = subprocess.run(
        [
            "docker",
            "ps",
            "-aq",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    return ids[0] if ids else None


def restart_service(service: str) -> dict:
    policy = load_policy()
    kind = (policy["services"].get(service) or {}).get("kind", "stateful")
    if service in STATEFUL_NAMES or kind != "stateless":
        return {"ok": False, "reason": f"{service} is stateful and cannot be restarted"}
    if service not in policy["allowlist"]:
        return {"ok": False, "reason": f"{service} is not allowlisted"}
    if service not in policy["services"]:
        return {"ok": False, "reason": f"{service} is unknown"}
    container_id = resolve_container(policy["project"], service)
    if not container_id:
        return {"ok": False, "reason": f"no container found for {service}"}
    result = subprocess.run(
        ["docker", "restart", container_id],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return {"ok": False, "reason": result.stderr.strip() or "docker restart failed"}
    return {"ok": True, "service": service, "container_id": container_id}


@app.get("/v1/self")
def self_health() -> dict:
    return {"status": "ok"}


@app.post("/v1/restart")
def restart(body: RestartRequest, authorization: str | None = Header(default=None)) -> dict:
    _authorize(authorization)
    if body.action != "restart":
        raise HTTPException(status_code=400, detail="only restart is supported")
    if not body.service or any(char in body.service for char in " /\\;&|$`"):
        raise HTTPException(status_code=400, detail="invalid service name")
    result = restart_service(body.service)
    if not result["ok"]:
        raise HTTPException(status_code=403, detail=result["reason"])
    return result


def main() -> None:
    import uvicorn

    if not _token():
        raise SystemExit("FAILGUARD_EXECUTOR_TOKEN is required")
    uvicorn.run(app, host="127.0.0.1", port=8091, log_level="warning")
