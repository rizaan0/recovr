from runner.scenarios import load_scenario, load_scenarios, validate
from refapp.topology import reaches, upstream
import yaml
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_call_graph_separates_the_two_branches():
    assert reaches("gateway", "beta")
    assert reaches("alpha", "beta")
    assert not reaches("gamma", "beta")
    assert reaches("beta", "postgres")
    assert reaches("gamma", "postgres")
    assert upstream("beta") == {"gateway", "alpha"}
    assert upstream("postgres") == {"gateway", "alpha", "beta", "gamma"}


def test_all_scenarios_load_and_name_their_files():
    scenarios = load_scenarios()
    assert {item.id for item in scenarios} == {
        "baseline",
        "slow-beta",
        "delay-alpha",
        "cpu-alpha",
        "memory-gamma",
        "crash-beta",
        "http-beta",
        "slow-db",
        "db-pool",
        "surge",
        "concurrent",
    }


def test_slow_beta_blames_beta_not_its_callers_or_sibling():
    scenario = load_scenario("slow-beta")
    assert scenario.origins == ("beta",)
    assert scenario.downstream_services == {"alpha", "gateway"}
    assert "gamma" in scenario.unaffected
    assert "alpha" in scenario.must_not_rank_as_origin
    assert "gateway" in scenario.must_not_rank_as_origin
    assert "gamma" in scenario.must_not_rank_as_origin


def test_delay_alpha_blames_the_caller_not_beta():
    scenario = load_scenario("delay-alpha")
    assert scenario.origins == ("alpha",)
    assert "beta" in scenario.unaffected
    assert "beta" not in scenario.downstream_services
    assert "beta" in scenario.must_not_rank_as_origin


def test_shared_database_faults_blame_postgres_not_either_client():
    for scenario_id in ("slow-db", "db-pool"):
        scenario = load_scenario(scenario_id)
        assert scenario.origins == ("postgres",)
        assert {"beta", "gamma", "alpha", "gateway"} <= scenario.downstream_services
        assert "beta" in scenario.must_not_rank_as_origin
        assert "gamma" in scenario.must_not_rank_as_origin


def test_concurrent_faults_keep_two_origins():
    scenario = load_scenario("concurrent")
    assert set(scenario.origins) == {"beta", "gamma"}
    assert "alpha" in scenario.downstream_services
    assert "gamma" not in scenario.downstream_services


def test_no_fault_scenarios_have_no_origin():
    for scenario_id in ("baseline", "surge"):
        scenario = load_scenario(scenario_id)
        assert scenario.origins == ()
        assert scenario.actions == ()
        assert scenario.downstream_services == set()


def test_cpu_fault_declares_the_request_spin():
    scenario = load_scenario("cpu-alpha")
    fault = scenario.actions[0]["fault"]
    assert fault["cpu"] is True
    assert fault["cpu_spin_ms"] == 200


def test_rejects_a_downstream_service_that_cannot_reach_the_origin():
    path = ROOT / "scenarios" / "slow-beta.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["downstream_effects"] = [
        {"service": "gamma", "symptom": "latency", "because_of": "beta"}
    ]
    data["unaffected"] = ["gateway", "alpha", "postgres"]
    data["must_not_rank_as_origin"] = [
        "gateway",
        "alpha",
        "gamma",
        "postgres",
        "loadgen",
        "scenario_runner",
    ]
    try:
        validate(data, source="synthetic")
    except ValueError as exc:
        assert "no call path" in str(exc)
    else:
        raise AssertionError("gamma was accepted as an effect of beta")
