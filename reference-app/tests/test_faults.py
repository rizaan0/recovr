from refapp.faults import FaultState


def test_delay_and_http_faults_clear():
    state = FaultState()
    state.apply({"delay_ms": 250, "http_errors": True})
    snapshot = state.snapshot("beta")
    assert snapshot["delay_ms"] == 250
    assert snapshot["http_errors"] is True
    assert snapshot["cpu_running"] is False
    state.clear()
    cleared = state.snapshot("beta")
    assert cleared["delay_ms"] == 0
    assert cleared["http_errors"] is False
    assert cleared["cpu_spin_ms"] == 0
