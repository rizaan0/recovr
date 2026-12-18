"""Load and validate ground-truth scenario manifests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from refapp.topology import HARNESS_NODES, RANKABLE_NODES, reaches

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"

MODES = frozenset(
    {
        "baseline",
        "service_delay",
        "caller_delay",
        "cpu",
        "memory",
        "crash",
        "errors",
        "db_delay",
        "connection_exhaustion",
        "surge",
        "concurrent",
    }
)
CLEANUP_STEPS = (
    "clear_service_faults",
    "reset_database_delay",
    "release_held_connections",
    "ensure_services_running",
)
REQUIRED_EXCLUSIONS = ("loadgen", "scenario_runner")


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    hypothesis: str
    misleading_symptom: str
    origins: tuple[str, ...]
    downstream_effects: tuple[dict, ...]
    unaffected: tuple[str, ...]
    must_not_rank_as_origin: tuple[str, ...]
    excluded_from_ranking: tuple[str, ...]
    actions: tuple[dict, ...]
    load_rps: float
    surge_rps: float | None
    warmup_seconds: float
    expected_trace: dict
    cleanup: tuple[str, ...]

    @property
    def mode(self) -> str:
        return str(self.expected_trace["mode"])

    @property
    def downstream_services(self) -> set[str]:
        return {str(item["service"]) for item in self.downstream_effects}


def validate(data: dict, source: str = "<memory>") -> Scenario:
    missing = [
        key
        for key in (
            "id",
            "title",
            "hypothesis",
            "misleading_symptom",
            "origins",
            "downstream_effects",
            "unaffected",
            "must_not_rank_as_origin",
            "excluded_from_ranking",
            "actions",
            "load_rps",
            "warmup_seconds",
            "expected_trace",
            "cleanup",
        )
        if key not in data
    ]
    if missing:
        raise ValueError(f"{source} missing {', '.join(missing)}")

    scenario_id = str(data["id"])
    origins = tuple(data["origins"])
    effects = tuple(data["downstream_effects"])
    unaffected = tuple(data["unaffected"])
    must_not = tuple(data["must_not_rank_as_origin"])
    excluded = tuple(data["excluded_from_ranking"])
    actions = tuple(data["actions"])
    expected = dict(data["expected_trace"])
    cleanup = tuple(data["cleanup"])
    mode = str(expected.get("mode", ""))

    def fail(message: str) -> None:
        raise ValueError(f"{scenario_id}: {message}")

    if mode not in MODES:
        fail(f"unknown mode {mode!r}")
    unknown_origins = set(origins) - RANKABLE_NODES
    if unknown_origins:
        fail(f"unknown origins {sorted(unknown_origins)}")
    if len(set(origins)) != len(origins):
        fail("duplicate origins")

    downstream: list[str] = []
    for effect in effects:
        service = str(effect.get("service", ""))
        because_of = str(effect.get("because_of", ""))
        if service not in RANKABLE_NODES:
            fail(f"downstream service {service!r} is not rankable")
        if because_of not in origins:
            fail(f"{service} is attributed to {because_of}, which is not an origin")
        if not reaches(service, because_of):
            fail(f"{service} has no call path to origin {because_of}")
        downstream.append(service)
    if len(set(downstream)) != len(downstream):
        fail("duplicate downstream services")
    overlap = set(origins) & set(downstream)
    if overlap:
        fail(f"origin also listed as downstream: {sorted(overlap)}")

    unaffected_set = set(unaffected)
    if unaffected_set != RANKABLE_NODES - set(origins) - set(downstream):
        fail(
            "unaffected services must be every rankable node that is neither "
            f"an origin nor a downstream effect; got {sorted(unaffected_set)}"
        )
    if set(must_not) & set(origins):
        fail("an origin is listed in must_not_rank_as_origin")
    if not (RANKABLE_NODES - set(origins)) <= set(must_not):
        fail("must_not_rank_as_origin is missing a non-origin rankable service")
    for name in REQUIRED_EXCLUSIONS:
        if name not in excluded:
            fail(f"excluded_from_ranking must include {name}")
    unknown_excluded = set(excluded) - HARNESS_NODES - {"scenario_runner", "connection_holder"}
    if unknown_excluded:
        fail(f"unknown harness exclusions {sorted(unknown_excluded)}")
    if tuple(cleanup) != CLEANUP_STEPS:
        fail(f"cleanup must be {list(CLEANUP_STEPS)}")
    if float(data["load_rps"]) <= 0:
        fail("load_rps must be positive")
    if float(data["warmup_seconds"]) < 0:
        fail("warmup_seconds must be >= 0")
    if not str(data["hypothesis"]).strip() or not str(data["misleading_symptom"]).strip():
        fail("hypothesis and misleading_symptom must be set")

    surge = data.get("surge_rps")
    if mode == "surge":
        if surge is None or float(surge) <= float(data["load_rps"]):
            fail("surge mode needs surge_rps above load_rps")
    elif surge is not None:
        fail("surge_rps is only valid for surge mode")

    _validate_actions(mode, origins, actions, expected, fail)
    return Scenario(
        id=scenario_id,
        title=str(data["title"]),
        hypothesis=str(data["hypothesis"]).strip(),
        misleading_symptom=str(data["misleading_symptom"]).strip(),
        origins=origins,
        downstream_effects=effects,
        unaffected=unaffected,
        must_not_rank_as_origin=must_not,
        excluded_from_ranking=excluded,
        actions=actions,
        load_rps=float(data["load_rps"]),
        surge_rps=None if surge is None else float(surge),
        warmup_seconds=float(data["warmup_seconds"]),
        expected_trace=expected,
        cleanup=cleanup,
    )


def _validate_actions(mode: str, origins: tuple[str, ...], actions: tuple[dict, ...], expected: dict, fail) -> None:
    if mode in {"baseline", "surge"}:
        if actions:
            fail("no-fault modes cannot inject actions")
        if origins:
            fail("no-fault modes cannot name an origin")
        return
    if not origins:
        fail("fault modes need at least one origin")
    if mode in {"service_delay", "caller_delay"}:
        delay_service = expected.get("delay_service")
        if delay_service not in origins:
            fail("delay_service must be an origin")
        if not any(item.get("service") == delay_service and "delay_ms" in item.get("fault", {}) for item in actions):
            fail("delay mode needs a delay_ms action on the origin")
    elif mode == "cpu":
        cpu_service = expected.get("cpu_service")
        if cpu_service not in origins:
            fail("cpu_service must be an origin")
        matched = [
            item
            for item in actions
            if item.get("service") == cpu_service and item.get("fault", {}).get("cpu") is True
        ]
        if not matched or "cpu_spin_ms" not in matched[0].get("fault", {}):
            fail("cpu mode needs cpu: true and an explicit cpu_spin_ms")
    elif mode == "memory":
        memory_service = expected.get("memory_service")
        if memory_service not in origins:
            fail("memory_service must be an origin")
        if not any(item.get("service") == memory_service and "memory_mb" in item.get("fault", {}) for item in actions):
            fail("memory mode needs memory_mb on the origin")
    elif mode == "crash":
        crash_service = expected.get("crash_service")
        if crash_service not in origins:
            fail("crash_service must be an origin")
    elif mode == "errors":
        error_service = expected.get("error_service")
        if error_service not in origins:
            fail("error_service must be an origin")
    elif mode == "db_delay":
        if origins != ("postgres",):
            fail("db_delay origin must be postgres")
        if not any("query_delay_ms" in item.get("database", {}) for item in actions):
            fail("db_delay needs query_delay_ms")
    elif mode == "connection_exhaustion":
        if origins != ("postgres",):
            fail("connection exhaustion origin must be postgres")
        if not any(item.get("database", {}).get("exhaust_connections") is True for item in actions):
            fail("connection exhaustion needs exhaust_connections")
    elif mode == "concurrent":
        if len(origins) < 2:
            fail("concurrent mode needs two origins")


def load_scenarios(directory: Path | None = None) -> list[Scenario]:
    root = directory or SCENARIO_DIR
    scenarios: list[Scenario] = []
    paths = sorted(root.glob("*.yaml"))
    if not paths:
        raise ValueError(f"no scenarios in {root}")
    seen: set[str] = set()
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        scenario = validate(data, source=str(path))
        if path.stem != scenario.id:
            raise ValueError(f"{path.name} must be named {scenario.id}.yaml")
        if scenario.id in seen:
            raise ValueError(f"duplicate scenario id {scenario.id}")
        seen.add(scenario.id)
        scenarios.append(scenario)
    return scenarios


def load_scenario(scenario_id: str) -> Scenario:
    for scenario in load_scenarios():
        if scenario.id == scenario_id:
            return scenario
    raise KeyError(scenario_id)
