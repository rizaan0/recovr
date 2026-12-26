"""Run the monitoring server, executor, or doctor.

  python -m failguard serve
  python -m failguard executor
  python -m failguard doctor
"""

from __future__ import annotations

import sys

from failguard.doctor import run
from failguard.executor import main as executor
from failguard.server import main as serve


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if command == "serve":
        serve()
        return
    if command == "executor":
        executor()
        return
    if command == "doctor":
        code, findings = run()
        if not findings:
            print("doctor: collector, resources, health checks, and request metrics are present")
        for finding in findings:
            print(f"doctor: {finding}")
        raise SystemExit(code)
    raise SystemExit("usage: python -m failguard [serve|executor|doctor]")


if __name__ == "__main__":
    main()
