"""In-process fault state for one reference service."""

from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import time
from pathlib import Path


def read_rss_bytes() -> int | None:
    status = Path("/proc/self/status")
    if not status.exists():
        return None
    for line in status.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return None


def read_cpu_ticks() -> int | None:
    """Sum user and system ticks for every process in this container."""
    proc = Path("/proc")
    if not proc.exists():
        return None
    total = 0
    found = False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            right = (entry / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
            total += int(right[11]) + int(right[12])
            found = True
        except (OSError, IndexError, ValueError):
            continue
    return total if found else None


def clk_tck() -> int | None:
    if not Path("/proc").exists():
        return None
    return os.sysconf(os.sysconf_names["SC_CLK_TCK"])


def read_cpu_usage_usec() -> int | None:
    v2 = Path("/sys/fs/cgroup/cpu.stat")
    if v2.exists():
        for line in v2.read_text(encoding="utf-8").splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    v1 = Path("/sys/fs/cgroup/cpuacct/cpuacct.usage")
    if v1.exists():
        return int(v1.read_text(encoding="utf-8").strip()) // 1000
    return None


class FaultState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.delay_ms = 0
        self.http_errors = False
        self.cpu_spin_ms = 0
        self._cpu_proc: subprocess.Popen[bytes] | None = None
        self._chunks: list[bytearray] = []
        self.memory_held_bytes = 0
        self.memory_target_bytes = 0
        self._mem_stop: threading.Event | None = None

    def apply(self, body: dict) -> None:
        if "delay_ms" in body:
            with self._lock:
                self.delay_ms = max(0, int(body["delay_ms"]))
        if "http_errors" in body:
            with self._lock:
                self.http_errors = bool(body["http_errors"])
        if "cpu_spin_ms" in body:
            with self._lock:
                self.cpu_spin_ms = max(0, int(body["cpu_spin_ms"]))
        if "cpu" in body:
            if bool(body["cpu"]):
                self.start_cpu()
                if "cpu_spin_ms" not in body:
                    with self._lock:
                        self.cpu_spin_ms = 200
            else:
                self.stop_cpu()
                with self._lock:
                    self.cpu_spin_ms = 0
        if "memory_mb" in body:
            self.set_memory_mb(int(body["memory_mb"]))
        if body.get("crash"):
            threading.Timer(0.2, lambda: os._exit(1)).start()

    def clear(self) -> None:
        with self._lock:
            self.delay_ms = 0
            self.http_errors = False
            self.cpu_spin_ms = 0
        self.stop_cpu()
        self.set_memory_mb(0)

    def start_cpu(self) -> None:
        self.stop_cpu()
        self._cpu_proc = subprocess.Popen(
            [sys.executable, "-c", "while True:\n    pass\n"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop_cpu(self) -> None:
        proc = self._cpu_proc
        self._cpu_proc = None
        if proc is None or proc.poll() is not None:
            return
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    def set_memory_mb(self, mb: int) -> None:
        if self._mem_stop is not None:
            self._mem_stop.set()
        with self._lock:
            self._chunks.clear()
            self.memory_held_bytes = 0
            self.memory_target_bytes = 0
        gc.collect()
        if mb <= 0:
            self._mem_stop = None
            return
        stop = threading.Event()
        self._mem_stop = stop
        target = mb * (1 << 20)
        with self._lock:
            self.memory_target_bytes = target

        def grow() -> None:
            while not stop.is_set():
                with self._lock:
                    if self.memory_held_bytes >= self.memory_target_bytes:
                        break
                    self._chunks.append(bytearray(1 << 20))
                    self.memory_held_bytes += 1 << 20
                time.sleep(0.05)

        threading.Thread(target=grow, name="ref-memory", daemon=True).start()

    def snapshot(self, role: str) -> dict:
        with self._lock:
            cpu_running = self._cpu_proc is not None and self._cpu_proc.poll() is None
            return {
                "service": role,
                "delay_ms": self.delay_ms,
                "http_errors": self.http_errors,
                "cpu_running": cpu_running,
                "cpu_spin_ms": self.cpu_spin_ms,
                "memory_held_bytes": self.memory_held_bytes,
                "memory_target_bytes": self.memory_target_bytes,
                "rss_bytes": read_rss_bytes(),
                "cpu_ticks": read_cpu_ticks(),
                "clk_tck": clk_tck(),
                "cpu_usage_usec": read_cpu_usage_usec(),
            }


FAULTS = FaultState()
