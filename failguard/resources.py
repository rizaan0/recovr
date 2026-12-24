"""Host-side Docker resource collection.

OpenTelemetry application SDKs do not emit container CPU, RSS, or network
counters. This collector reads Docker stats for the Compose project and maps
each container to the Compose service name, which stays stable when the
container is recreated.
"""

from __future__ import annotations

import json
import subprocess
import time

APP_SERVICES = ("gateway", "alpha", "beta", "gamma", "postgres")


def collect(project: str = "failguard-ref") -> list[dict]:
    containers = _project_containers(project)
    stats_by_id = _stats_many([container["id"] for container in containers if container["service"] in APP_SERVICES])
    samples = []
    seen = set()
    for container in containers:
        service = container["service"]
        if service not in APP_SERVICES:
            continue
        seen.add(service)
        stats = stats_by_id.get(container["id"]) or stats_by_id.get(container["id"][:12])
        samples.append(
            {
                "service": service,
                "status": "ok" if stats else "unknown",
                "container_id": container["id"],
                "cpu_percent": None if stats is None else stats["cpu_percent"],
                "memory_rss_bytes": None if stats is None else stats["memory_rss_bytes"],
                "network_rx_bytes": None if stats is None else stats["network_rx_bytes"],
                "network_tx_bytes": None if stats is None else stats["network_tx_bytes"],
                "sockets": _socket_count(container["id"]) if service != "postgres" else None,
                "restart_count": container["restart_count"],
                "started_at": container["started_at"],
                "ingestion_time": time.time(),
                "event_time": time.time(),
            }
        )
    for service in APP_SERVICES:
        if service not in seen:
            samples.append(
                {
                    "service": service,
                    "status": "unknown",
                    "container_id": None,
                    "cpu_percent": None,
                    "memory_rss_bytes": None,
                    "network_rx_bytes": None,
                    "network_tx_bytes": None,
                    "sockets": None,
                    "ingestion_time": time.time(),
                }
            )
    return samples


def _project_containers(project: str) -> list[dict]:
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
        capture_output=True,
        text=True,
        check=False,
    )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    containers = []
    for container_id in ids:
        inspected = subprocess.run(
            ["docker", "inspect", container_id],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspected.returncode != 0:
            continue
        payload = json.loads(inspected.stdout)[0]
        labels = payload.get("Config", {}).get("Labels") or {}
        containers.append(
            {
                "id": payload.get("Id", container_id),
                "service": labels.get("com.docker.compose.service", ""),
                "restart_count": int(payload.get("RestartCount") or 0),
                "started_at": (payload.get("State") or {}).get("StartedAt"),
            }
        )
    return containers


def _stats_many(container_ids: list[str]) -> dict[str, dict]:
    if not container_ids:
        return {}
    result = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}", *container_ids],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return {}
    parsed: dict[str, dict] = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        memory = str(row.get("MemUsage", "")).split("/")[0].strip()
        network = str(row.get("NetIO", "0B / 0B")).split("/")
        sample = {
            "cpu_percent": _percent(row.get("CPUPerc")),
            "memory_rss_bytes": _bytes(memory),
            "network_rx_bytes": _bytes(network[0].strip()) if network else None,
            "network_tx_bytes": _bytes(network[1].strip()) if len(network) > 1 else None,
        }
        container_id = str(row.get("ID") or row.get("Container") or "")
        if container_id:
            parsed[container_id] = sample
            parsed[container_id[:12]] = sample
    return parsed


def _socket_count(container_id: str) -> int | None:
    result = subprocess.run(
        ["docker", "exec", container_id, "cat", "/proc/net/tcp"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    lines = [line for line in result.stdout.splitlines()[1:] if line.strip()]
    return len(lines)


def _percent(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip().rstrip("%")
    try:
        return float(text)
    except ValueError:
        return None


def _bytes(value: str) -> int | None:
    text = value.strip()
    if not text:
        return None
    units = {"B": 1, "KB": 1000, "KIB": 1024, "MB": 1000**2, "MIB": 1024**2, "GB": 1000**3, "GIB": 1024**3}
    number = ""
    unit = ""
    for char in text:
        if char.isdigit() or char == ".":
            number += char
        elif not char.isspace():
            unit += char
    if not number:
        return None
    scale = units.get(unit.upper(), 1)
    return int(float(number) * scale)
