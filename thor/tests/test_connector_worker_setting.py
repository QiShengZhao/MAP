"""Thor alone owns activation of registered signal polling."""


def test_thor_signal_worker_setting_is_explicit_opt_in(monkeypatch):
    from thor.core.config import Settings
    monkeypatch.delenv("THOR_SIGNAL_CONNECTORS_ENABLED", raising=False)
    assert Settings(_env_file=None).THOR_SIGNAL_CONNECTORS_ENABLED is False
    monkeypatch.setenv("THOR_SIGNAL_CONNECTORS_ENABLED", "true")
    assert Settings(_env_file=None).THOR_SIGNAL_CONNECTORS_ENABLED is True
