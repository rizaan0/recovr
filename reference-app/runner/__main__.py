"""Operate the reference fixture from a shell.

Examples:
  python -m runner list
  python -m runner up
  python -m runner run slow-beta
  python -m runner down
"""

from __future__ import annotations

import argparse
import json
import time

import httpx

from runner.harness import BUSINESS, Harness
from runner.scenarios import load_scenario, load_scenarios


def main() -> None:
    parser = argparse.ArgumentParser(description="Reference fixture runner")
    parser.add_argument("command", choices=("list", "up", "down", "run"))
    parser.add_argument("scenario", nargs="?")
    parser.add_argument("--otlp", default="")
    args = parser.parse_args()
    if args.command == "list":
        for scenario in load_scenarios():
            print(f"{scenario.id}\torigins={','.join(scenario.origins) or '-'}\t{scenario.title}")
        return
    harness = Harness(args.otlp)
    if args.command == "up":
        harness.up()
        print("reference fixture is up")
        return
    if args.command == "down":
        harness.down()
        print("reference fixture is down")
        return
    if not args.scenario:
        raise SystemExit("run requires a scenario id")
    scenario = load_scenario(args.scenario)
    try:
        harness.apply(scenario)
        time.sleep(scenario.warmup_seconds)
        response = httpx.get(f"{BUSINESS['gateway']}/work", timeout=10.0)
        print(json.dumps({"status": response.status_code, "body": response.json()}, indent=2))
    finally:
        harness.reset()


if __name__ == "__main__":
    main()
