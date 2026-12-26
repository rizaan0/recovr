"""Provider-agnostic CI and experiment commands."""

from __future__ import annotations

import argparse
import json
import sys

from failguard.ci import smoke, validate, verify
from failguard.experiments import ExperimentError, latest_report, request_stop, run_experiment, run_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m failguard")
    sub = parser.add_subparsers(dest="command", required=True)

    ci = sub.add_parser("ci")
    ci.add_argument("action", choices=["validate", "smoke", "verify"])

    experiment = sub.add_parser("experiment")
    experiment.add_argument("action", choices=["run", "stop", "report"])
    experiment.add_argument("scenario", nargs="?")
    experiment.add_argument("--confirm", action="store_true")
    experiment.add_argument("--target")
    experiment.add_argument("--suite", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "ci":
            payload = {"validate": validate, "smoke": smoke, "verify": verify}[args.action]()
            _print(payload)
            return 0 if payload["ok"] else 1
        if args.action == "stop":
            payload = request_stop()
            _print(payload)
            return 0
        if args.action == "report":
            payload = latest_report()
            _print(payload)
            return 0 if payload.get("ok") else 1
        if args.suite:
            payload = run_suite(
                ["cpu-alpha", "slow-beta", "http-beta", "crash-beta"],
                target=args.target,
                confirm=args.confirm,
            )
            _print(payload)
            return 0 if payload["ok"] else 1
        if not args.scenario:
            raise ExperimentError("scenario id is required", 2)
        payload = run_experiment(args.scenario, target=args.target, confirm=args.confirm)
        _print(payload)
        return 0 if payload.get("ok") else 1
    except ExperimentError as error:
        _print({"ok": False, "error": str(error)})
        return error.code
    except Exception as error:
        _print({"ok": False, "error": str(error)})
        return 1


def _print(payload: dict) -> None:
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")
