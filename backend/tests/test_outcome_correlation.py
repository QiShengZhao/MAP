"""Tests-first exact outcome/Metric Registry correlation contract."""
from types import SimpleNamespace

import pytest

from app.analytics.outcome_correlation import (
    OutcomeCorrelationError, explain_outcome,
)
from agent.intelligence.outcome.settler import (
    _registry_metric_identity, _settled_event_payload,
)


def _rows(**outcome_overrides):
    decision = SimpleNamespace(id="decision-1", tenant_id="tenant-a",
                               env="prod", expected_signal="orders")
    outcome_values = {
        "decision_id": "decision-1", "tenant_id": "tenant-a", "env": "prod",
        "metric_name": "order_count", "metric_version": 3,
        "source_signal_id": "",
    }
    outcome_values.update(outcome_overrides)
    outcome = SimpleNamespace(**outcome_values)
    metric = SimpleNamespace(id="metric-1", name="order_count", current_version=3,
                             status="active")
    return decision, outcome, metric


def test_registered_metric_link_is_versioned_and_replay_stable():
    decision, outcome, metric = _rows()
    first = explain_outcome(decision=decision, outcome=outcome, metric=metric)
    replay = explain_outcome(decision=decision, outcome=outcome, metric=metric)
    assert first == replay
    assert first.version == 1
    assert first.status == "metric_linked"
    assert first.metric_name == "order_count"
    assert first.metric_version == 3
    assert first.source_signal_id == ""


def test_missing_registry_identity_fails_closed_without_guessing_signal():
    decision, outcome, _metric = _rows(metric_name="", metric_version=0)
    result = explain_outcome(decision=decision, outcome=outcome, metric=None)
    assert result.status == "unmatched"
    assert result.reason == "metric_registry_identity_missing"


def test_tenant_env_mismatch_is_rejected():
    decision, outcome, metric = _rows()
    outcome.tenant_id = "tenant-b"
    with pytest.raises(OutcomeCorrelationError, match="tenant or env"):
        explain_outcome(decision=decision, outcome=outcome, metric=metric)


def test_forged_source_signal_id_cannot_cross_scope():
    decision, outcome, metric = _rows(source_signal_id="signal-1")
    signal = SimpleNamespace(id="signal-1", tenant_id="tenant-b", env="prod")
    with pytest.raises(OutcomeCorrelationError, match="scope or id"):
        explain_outcome(decision=decision, outcome=outcome, metric=metric,
                       signal=signal)


def test_signal_id_requires_exact_authority_row():
    decision, outcome, metric = _rows(source_signal_id="signal-1")
    result = explain_outcome(decision=decision, outcome=outcome, metric=metric)
    assert result.status == "unmatched"
    assert result.reason == "signal_authority_not_loaded"
    signal = SimpleNamespace(id="signal-1", tenant_id="tenant-a", env="prod")
    linked = explain_outcome(decision=decision, outcome=outcome, metric=metric,
                             signal=signal)
    assert linked.status == "signal_linked"
    assert linked.source_signal_id == "signal-1"


def test_metric_name_cannot_be_claimed_for_another_decision_signal():
    decision, outcome, metric = _rows(metric_name="gmv")
    with pytest.raises(OutcomeCorrelationError, match="metric identity"):
        explain_outcome(decision=decision, outcome=outcome, metric=metric)


def test_metric_version_mismatch_fails_closed():
    decision, outcome, metric = _rows(metric_version=2)
    result = explain_outcome(decision=decision, outcome=outcome, metric=metric)
    assert result.status == "unmatched"
    assert result.reason == "metric_version_not_current"


def test_historical_metric_version_requires_exact_immutable_snapshot():
    decision, outcome, metric = _rows(metric_version=2)
    version = SimpleNamespace(spec_id="metric-1", version=2)
    result = explain_outcome(decision=decision, outcome=outcome, metric=metric,
                             metric_version_row=version)
    assert result.status == "metric_linked"
    bad = SimpleNamespace(spec_id="metric-2", version=2)
    result = explain_outcome(decision=decision, outcome=outcome, metric=metric,
                             metric_version_row=bad)
    assert result.status == "unmatched"
    assert result.reason == "metric_version_not_available"


def test_inactive_metric_fails_closed():
    decision, outcome, metric = _rows()
    metric.status = "deprecated"
    result = explain_outcome(decision=decision, outcome=outcome, metric=metric)
    assert result.status == "unmatched"
    assert result.reason == "metric_inactive"


def test_settled_event_replay_keeps_persisted_metric_snapshot():
    decision = SimpleNamespace(id="decision-1", domain="commerce",
                               playbook_id="playbook-1")
    outcome = SimpleNamespace(
        window="primary", verdict="hit", observed_delta=1.0,
        baseline_value=0.0, feeds_rsi=True, env="prod", tenant_id="tenant-a",
        observed_signal="orders", confounded_reason="",
        correlation_version=1, metric_name="order_count", metric_version=3,
        source_signal_id="", settled_at=None)
    first = _settled_event_payload(decision, outcome)
    replay = _settled_event_payload(decision, outcome)
    assert first == replay
    assert first["metric_name"] == "order_count"
    assert first["metric_version"] == 3
    assert first["correlation_version"] == 1


@pytest.mark.asyncio
async def test_settler_reads_only_active_registry_identity():
    decision = SimpleNamespace(expected_signal="orders")

    class Db:
        async def scalar(self, _query):
            return SimpleNamespace(current_version=4, status="active")

    assert await _registry_metric_identity(Db(), decision) == ("order_count", 4)

    class NoMetricDb:
        async def scalar(self, _query):
            return None

    assert await _registry_metric_identity(NoMetricDb(), decision) == ("", 0)
