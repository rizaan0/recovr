"""Run the monitoring server, executor, doctor, CI checks, or experiments.

  python -m failguard serve
  python -m failguard executor
  python -m failguard doctor
  python -m failguard ci validate|smoke|verify
  python -m failguard experiment run <scenario> --confirm
  python -m failguard experiment stop
  python -m failguard experiment report
"""

from __future__ import annotations

import sys

from failguard.cli import main as cli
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
    if command in {"ci", "experiment"}:
        raise SystemExit(cli(sys.argv[1:]))
    raise SystemExit("usage: python -m failguard [serve|executor|doctor|ci|experiment]")


if __name__ == "__main__":
    main()
