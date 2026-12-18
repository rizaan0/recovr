"""Shared cleanup and fault application for the reference fixture."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import httpx

from runner.scenarios import Scenario

ROOT = Path(__file__).resolve().parents[1]
BUSINESS = {
    "gateway": "http://127.0.0.1:18080",
    "alpha": "http://127.0.0.1:18081",
    "beta": "http://127.0.0.1:18082",
    "gamma": "http://127.0.0.1:18083",
}
CONTROL = {
    "gateway": "http://127.0.0.1:19090",
    "alpha": "http://127.0.0.1:19091",
    "beta": "http://127.0.0.1:19092",
    "gamma": "http://127.0.0.1:19093",
}


class Harness:
    def __init__(self, otlp_endpoint: str) -> None:
        self.otlp_endpoint = otlp_endpoint
        self._limit_lock = threading.Lock()
        self._limited = False

    def compose(self, *args: str, timeout: int = 180) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = self.otlp_endpoint
        result = subprocess.run(
            ["docker", "compose", *args],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"docker compose {' '.join(args)} failed\n{result.stdout}\n{result.stderr}"
            )
        return result

    def up(self) -> None:
        self.compose("down", "-v", "--remove-orphans", timeout=180)
        self.compose("up", "-d", "--build", timeout=600)
        self.wait_ready()

    def down(self) -> None:
        self.compose("down", "-v", "--remove-orphans", timeout=180)

    def wait_ready(self, timeout: float = 90) -> None:
        deadline = time.time() + timeout
        last_error: Exception | None = None
        pending = set(BUSINESS)
        db_ready = False
        while time.time() < deadline and (pending or not db_ready):
            for service in list(pending):
                try:
                    response = httpx.get(f"{BUSINESS[service]}/live", timeout=1.0)
                    if response.status_code == 200:
                        pending.discard(service)
                except httpx.HTTPError as exc:
                    last_error = exc
            if not db_ready:
                result = self._psql("SELECT query_delay_ms FROM ref_fault WHERE id = 1", check=False)
                if result.returncode == 0:
                    db_ready = True
                else:
                    last_error = RuntimeError(result.stderr.strip() or result.stdout.strip())
            if pending or not db_ready:
                time.sleep(0.5)
        if pending or not db_ready:
            logs = self.compose("logs", "--tail", "120")
            raise TimeoutError(
                f"stack not ready services={sorted(pending)} db={db_ready} last={last_error}\n{logs.stdout}\n{logs.stderr}"
            )
        # One user-visible call warms database connections before measurements.
        self.wait_work(timeout=30)

    def wait_work(self, timeout: float = 20) -> None:
        deadline = time.time() + timeout
        last: Exception | str | None = None
        while time.time() < deadline:
            try:
                response = httpx.get(f"{BUSINESS['gateway']}/work", timeout=5.0)
                if response.status_code == 200 and response.json().get("ok") is True:
                    return
                last = f"status {response.status_code} body {response.text[:300]}"
            except httpx.HTTPError as exc:
                last = exc
            time.sleep(0.5)
        raise TimeoutError(f"gateway /work did not succeed: {last}")

    def apply(self, scenario: Scenario) -> None:
        for action in scenario.actions:
            if "service" in action:
                self._post_fault(str(action["service"]), dict(action["fault"]))
            database = action.get("database")
            if database:
                if "query_delay_ms" in database:
                    self.set_query_delay(int(database["query_delay_ms"]))
                if database.get("exhaust_connections") is True:
                    self.set_connection_limit(0)

    def reset(self) -> None:
        self.set_connection_limit(-1)
        self._set_query_delay_quietly(0)
        self.compose("start")
        self._wait_live()
        for url in CONTROL.values():
            try:
                httpx.delete(f"{url}/faults", timeout=2.0)
            except httpx.HTTPError:
                pass
        self._set_query_delay_quietly(0)

    def set_query_delay(self, delay_ms: int) -> None:
        self._psql(
            f"UPDATE ref_fault SET query_delay_ms = {int(delay_ms)} WHERE id = 1"
        )

    def set_connection_limit(self, limit: int) -> None:
        with self._limit_lock:
            self._psql(f"ALTER USER refapp CONNECTION LIMIT {int(limit)}")
            self._limited = limit == 0

    def _psql(self, sql: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = self.otlp_endpoint
        result = subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "ref",
                "-d",
                "ref",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                sql,
            ],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if check and result.returncode != 0:
            raise RuntimeError(f"psql failed: {sql}\n{result.stdout}\n{result.stderr}")
        return result

    def _set_query_delay_quietly(self, delay_ms: int) -> None:
        try:
            self.set_query_delay(delay_ms)
        except Exception:
            return

    def _post_fault(self, service: str, fault: dict) -> None:
        try:
            httpx.post(f"{CONTROL[service]}/faults", json=fault, timeout=3.0)
        except httpx.HTTPError:
            if not fault.get("crash"):
                raise

    def _wait_live(self, timeout: float = 40) -> None:
        deadline = time.time() + timeout
        pending = set(BUSINESS)
        while time.time() < deadline and pending:
            for service in list(pending):
                try:
                    response = httpx.get(f"{BUSINESS[service]}/live", timeout=1.0)
                    if response.status_code == 200:
                        pending.discard(service)
                except httpx.HTTPError:
                    pass
            if pending:
                time.sleep(0.4)
        if pending:
            raise TimeoutError(f"services did not return: {sorted(pending)}")
