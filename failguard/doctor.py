"""Report missing monitoring integrations. Missing data is not treated as healthy."""

from __future__ import annotations

import subprocess

import httpx

SERVICES = ("gateway", "alpha", "beta", "gamma")


def run(base_url: str = "http://127.0.0.1:8090") -> tuple[int, list[str]]:
    findings: list[str] = []
    docker = subprocess.run(["docker", "info"], capture_output=True, text=True, check=False)
    if docker.returncode != 0:
        detail = (docker.stderr or docker.stdout or "docker info failed").strip().splitlines()
        findings.append(f"docker engine is unavailable: {detail[-1] if detail else 'unknown error'}")

    try:
        health = httpx.get("http://127.0.0.1:13133/", timeout=2)
        if health.status_code != 200:
            findings.append("collector health check failed")
    except httpx.HTTPError:
        findings.append("collector is unreachable")

    try:
        httpx.get(f"{base_url}/v1/self", timeout=2).raise_for_status()
    except httpx.HTTPError:
        findings.append("FailGuard query API is unreachable")
        return 1, findings

    for service in SERVICES:
        resource = httpx.get(f"{base_url}/v1/services/{service}/resources", timeout=3).json()
        if resource.get("status") != "ok" or resource.get("cpu_percent") is None:
            findings.append(f"{service} resource telemetry is {resource.get('status', 'unknown')}")
        health = httpx.get(f"{base_url}/v1/services/{service}/health", timeout=3).json()
        if health.get("status") != "up":
            findings.append(f"{service} health check is {health.get('status', 'unknown')}")
        metric = httpx.get(
            f"{base_url}/v1/services/{service}/metrics/http.server.request.count",
            timeout=3,
        ).json()
        if metric.get("status") == "unknown":
            findings.append(f"{service} request count is unknown")
    return (1 if findings else 0), findings
