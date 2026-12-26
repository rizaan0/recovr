"""Phase 8 CI and experiment authorization tests."""

from __future__ import annotations

import json
from pathlib import Path

from failguard.ci import smoke, validate
from failguard.cli import main
from failguard.experiments import ExperimentError, authorize, load_scenario, score
from failguard.ci_config import load_experiments


def test_default_configuration_validates():
    result = validate()
    assert result["ok"] is True
    assert result["kind"] == "validate"
    assert any(item["name"] == "experiments.enabled" and "disabled" in item["detail"] for item in result["checks"])


def test_cli_validate_prints_json_and_succeeds(capsys):
    code = main(["ci", "validate"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["ok"] is True


def test_smoke_check_fails_when_endpoint_is_down():
    result = smoke(
        {
            "smoke": [
                {
                    "name": "missing-app",
                    "url": "http://127.0.0.1:1/live",
                    "expect_status": 200,
                    "block": True,
                }
            ]
        }
    )
    assert result["ok"] is False
    assert result["blocking_failures"] == 1


def test_experiments_are_disabled_by_default():
    config = load_experiments()
    assert config["enabled"] is False
    assert config["allowed_targets"] == []
    try:
        authorize(config, "cpu-alpha", "failguard-ref", True)
        raise AssertionError("disabled experiments must be rejected")
    except ExperimentError as error:
        assert "disabled" in str(error)


def test_unauthorized_target_and_missing_confirmation_are_rejected():
    config = load_experiments()
    config.update({"enabled": True, "allowed_targets": ["failguard-ref"], "environment": "test"})
    try:
        authorize(config, "cpu-alpha", "production-app", True)
        raise AssertionError("unauthorized target must be rejected")
    except ExperimentError as error:
        assert "not authorized" in str(error)
    try:
        authorize(config, "cpu-alpha", "failguard-ref", False)
        raise AssertionError("missing confirmation must be rejected")
    except ExperimentError as error:
        assert "confirmation" in str(error)


def test_production_environment_is_rejected():
    config = load_experiments()
    config.update({"enabled": True, "allowed_targets": ["failguard-ref"], "environment": "production"})
    try:
        authorize(config, "cpu-alpha", "failguard-ref", True)
        raise AssertionError("production must be rejected")
    except ExperimentError as error:
        assert "environment" in str(error)


def test_scenario_loader_rejects_path_traversal_and_scores_diagnosis():
    config = load_experiments()
    try:
        authorize({**config, "enabled": True, "allowed_targets": ["failguard-ref"]}, "../etc/passwd", "failguard-ref", True)
        raise AssertionError("unsafe scenario id must be rejected")
    except ExperimentError:
        pass
    scenario = load_scenario(config, "cpu-alpha")
    scored = score(scenario, {"services": ["alpha", "gateway"]}, {"causes": ["alpha"]})
    assert scored["detected"] is True
    assert scored["diagnosed"] is True
    missed = score(scenario, {"services": ["gateway"]}, {"causes": ["gateway"]})
    assert missed["missed_faults"] == ["alpha"]
    assert missed["incorrect_services"] == ["gateway"]


def test_validate_fails_when_duration_limit_is_missing(tmp_path: Path):
    path = tmp_path / "experiments.yaml"
    path.write_text(
        "enabled: false\nenvironment: test\nallowed_environments: [test]\nallowed_targets: []\nmax_duration_seconds: 0\n",
        encoding="utf-8",
    )
    from failguard.ci_config import load_experiments as load

    result = validate(experiments=load(path))
    assert result["ok"] is False
    assert any(item["name"] == "experiments.max_duration_seconds" and not item["ok"] for item in result["checks"])
