"""3F1-1/3F3-1 replay pipeline: gate/shadow are explicit boundaries."""

import pytest

from agent.intelligence.policy.bandit import ContextualBandit
from agent.intelligence.policy.pipeline import (
    PipelineConflict, PolicyPipeline, PolicyPipelineError,
)


class _Signals:
    version = "signals-v1"

    def features(self, context):
        return {"x": float(context["x"]), "bias": 1.0}


def _bandit():
    return ContextualBandit(
        tenant_id="tenant-a", env="sim", actions=("keep", "change"),
        feature_adapter=_Signals(), seed=7, policy_version=2,
        epsilon=0.1, learning_rate=0.05)


def _events(n=30):
    return [
        {"tenant_id": "tenant-a", "env": "sim", "context": {"x": i % 2},
         "action": "keep" if i % 2 == 0 else "change", "reward": 1.0 if i % 2 == 0 else .4,
         "propensity": .5, "safety": .9 if i % 2 == 0 else .8,
         "cost": 1.0, "latency": 20.0 + (i % 3)}
        for i in range(n)
    ]


def _candidate_policy(_context):
    return {"keep": .75, "change": .25}


def _baseline_policy(_context):
    return {"keep": .5, "change": .5}


def test_pipeline_updates_bandit_and_produces_candidate_evidence_without_serving():
    seen = []

    def gate(candidate):
        seen.append(candidate)
        return {"approved": True, "reason": "approved"}

    def shadow(*, candidate, events, report):
        assert candidate.payload["serving_enabled"] is False
        assert len(events) == 30
        assert report.gate_passed is False  # shadow only sees provisional report
        return {"passed": True, "sample_count": len(events), "tenant_id": "tenant-a", "env": "sim"}

    pipeline = PolicyPipeline(_bandit(), baseline_policy=_baseline_policy,
                              gate_adapter=gate, shadow_adapter=shadow,
                              minimum_samples=10, learning_enabled=True)
    report = pipeline.run_sync(_events(), idempotency_key="replay-1",
                               candidate_policy=_candidate_policy)

    assert report.approved is True
    assert report.fail_closed is False
    assert report.shadow_passed is True
    assert set(report.metrics) == {"reward", "safety", "cost", "latency"}
    assert all(item.sample_count == 30 for item in report.metrics.values())
    assert report.candidate.payload["serving_enabled"] is False
    assert report.candidate.payload["tenant_id"] == "tenant-a"
    assert report.candidate.payload["env"] == "sim"
    assert report.evidence["ope"]["reward"]["trigger"] == "ope"
    assert len(seen) == 1


def test_gate_rejection_is_fail_closed_and_never_calls_shadow():
    shadow_calls = []
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_baseline_policy,
        gate_adapter=lambda _candidate: {"approved": False, "reason": "eval_gate_failed"},
        shadow_adapter=lambda **_kwargs: shadow_calls.append(True), minimum_samples=10,
        learning_enabled=True)
    report = pipeline.run_sync(_events(), idempotency_key="replay-gate",
                               candidate_policy=_candidate_policy)
    assert report.approved is False
    assert report.fail_closed is True
    assert report.blocked_reason == "change_gate_rejected"
    assert report.shadow_report is None
    assert shadow_calls == []


def test_insufficient_data_is_fail_closed_before_update_gate_or_shadow():
    bandit = _bandit()
    calls = []
    pipeline = PolicyPipeline(
        bandit, baseline_policy=_baseline_policy,
        gate_adapter=lambda _candidate: calls.append("gate"),
        shadow_adapter=lambda **_kwargs: calls.append("shadow"), minimum_samples=3,
        learning_enabled=True)
    report = pipeline.run_sync(_events(2), idempotency_key="too-small",
                               candidate_policy=_candidate_policy)
    assert report.blocked_reason == "insufficient_data"
    assert report.fail_closed is True
    assert bandit.state()["state_version"] == 1
    assert calls == []


def test_idempotency_returns_same_report_and_conflict_fails_loud():
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_baseline_policy,
        gate_adapter=lambda _candidate: {"approved": False}, minimum_samples=10,
        learning_enabled=True)
    first = pipeline.run_sync(_events(), idempotency_key="same",
                              candidate_policy=_candidate_policy)
    second = pipeline.run_sync(_events(), idempotency_key="same",
                               candidate_policy=_candidate_policy)
    assert second is first
    changed = _events()
    changed[0]["reward"] = 0.0
    with pytest.raises(PipelineConflict):
        pipeline.run_sync(changed, idempotency_key="same",
                          candidate_policy=_candidate_policy)


def test_scope_mismatch_is_rejected():
    pipeline = PolicyPipeline(_bandit(), baseline_policy=_baseline_policy)
    row = _events(1)[0]
    row["tenant_id"] = "tenant-b"
    with pytest.raises(Exception, match="tenant_id and env"):
        pipeline.run_sync([row], idempotency_key="bad-scope")


def test_learning_is_disabled_by_default_without_touching_incumbent_or_adapters(monkeypatch):
    monkeypatch.delenv("POLICY_LEARNING_ENABLED", raising=False)
    bandit = _bandit()
    calls = []
    pipeline = PolicyPipeline(
        bandit, baseline_policy=_baseline_policy,
        gate_adapter=lambda _candidate: calls.append("gate"),
        shadow_adapter=lambda **_kwargs: calls.append("shadow"), minimum_samples=1)
    report = pipeline.run_sync(_events(), idempotency_key="learning-off",
                               candidate_policy=_candidate_policy)
    assert report.blocked_reason == "policy_learning_disabled"
    assert report.candidate is None
    assert report.gate_report is None and report.shadow_report is None
    assert report.evidence["incumbent_serving_unchanged"] is True
    assert bandit.state()["state_version"] == 1
    assert calls == []


def test_policy_learning_env_flag_enables_existing_training_path(monkeypatch):
    monkeypatch.setenv("POLICY_LEARNING_ENABLED", "true")
    calls = []
    pipeline = PolicyPipeline(
        _bandit(), baseline_policy=_baseline_policy,
        gate_adapter=lambda _candidate: (calls.append("gate") or {"approved": False}),
        minimum_samples=10)
    report = pipeline.run_sync(_events(), idempotency_key="learning-env-on",
                               candidate_policy=_candidate_policy)
    assert report.blocked_reason == "change_gate_rejected"
    assert report.candidate is not None
    assert calls == ["gate"]


class _MissingSignals:
    version = "signals-missing"

    def features(self, _context):
        return {}


class _ExplodingSignals:
    version = "signals-exploding"

    def features(self, _context):
        raise RuntimeError("token=do-not-leak")


class _BadSignals:
    version = "signals-bad"

    def features(self, _context):
        return {"secret_token": float("nan")}


def _incumbent():
    return ContextualBandit(
        tenant_id="tenant-a", env="sim", actions=("keep", "change"),
        feature_adapter=_Signals(), seed=19, policy_version=9,
        epsilon=0.0, learning_rate=0.05)


@pytest.mark.parametrize("adapter", [_MissingSignals(), _ExplodingSignals()])
def test_feature_adapter_failure_falls_back_without_candidate_gate_or_shadow(adapter):
    calls = []
    bandit = _bandit()
    # Ensure fallback does not accidentally use the broken learning adapter.
    bandit.feature_adapter = adapter
    pipeline = PolicyPipeline(
        bandit, baseline_policy=_incumbent(),
        gate_adapter=lambda _candidate: calls.append("gate"),
        shadow_adapter=lambda **_kwargs: calls.append("shadow"), minimum_samples=10,
        learning_enabled=True)
    report = pipeline.run_sync(_events(), idempotency_key="feature-fallback")
    assert report.blocked_reason == "feature_adapter_fallback"
    assert report.candidate is None and report.gate_report is None
    assert report.shadow_report is None and calls == []
    assert report.fallback_report is not None
    assert report.fallback_report.tenant_id == "tenant-a"
    assert report.fallback_report.env == "sim"
    assert report.fallback_report.action in {"keep", "change"}
    assert set(report.fallback_report.action_space) == {"keep", "change"}
    assert "token=do-not-leak" not in repr(report.as_dict())
    assert bandit.state()["state_version"] == 1


def test_feature_data_quality_error_is_not_disguised_as_fallback():
    bandit = _bandit()
    bandit.feature_adapter = _BadSignals()
    pipeline = PolicyPipeline(bandit, baseline_policy=_incumbent(),
                              minimum_samples=10, learning_enabled=True)
    with pytest.raises(PolicyPipelineError, match="feature data quality"):
        pipeline.run_sync(_events(), idempotency_key="bad-feature")
    assert bandit.state()["state_version"] == 1


def test_fallback_rejects_cross_scope_and_unauthorized_actions():
    bandit = _bandit()
    bandit.feature_adapter = _MissingSignals()
    cross_scope = ContextualBandit(
        tenant_id="tenant-b", env="sim", actions=("keep", "change"),
        feature_adapter=_Signals(), seed=1)
    pipeline = PolicyPipeline(bandit, baseline_policy=cross_scope,
                              minimum_samples=10, learning_enabled=True)
    with pytest.raises(PolicyPipelineError, match="baseline tenant scope"):
        pipeline.run_sync(_events(), idempotency_key="cross-scope-fallback")

    class _InvalidBaseline:
        tenant_id = "tenant-a"
        env = "sim"
        actions = ("keep", "change")

        def __call__(self, _context):
            return "delete-everything"

    invalid = PolicyPipeline(bandit, baseline_policy=_InvalidBaseline(),
                             minimum_samples=10, learning_enabled=True)
    with pytest.raises(PolicyPipelineError, match="baseline action is not allowed"):
        invalid.run_sync(_events(), idempotency_key="invalid-action-fallback")

    metadata_mismatch = {"tenant_id": "tenant-b", "env": "sim",
                         "actions": ("keep", "change"), "keep": .5, "change": .5}
    mapped = PolicyPipeline(bandit, baseline_policy=metadata_mismatch,
                             minimum_samples=10, learning_enabled=True)
    with pytest.raises(PolicyPipelineError, match="baseline tenant scope"):
        mapped.run_sync(_events(), idempotency_key="mapped-scope-fallback")


def test_unscoped_callable_is_allowed_for_ope_but_rejected_for_security_fallback():
    bandit = _bandit()
    bandit.feature_adapter = _MissingSignals()
    pipeline = PolicyPipeline(bandit, baseline_policy=_baseline_policy,
                              minimum_samples=10, learning_enabled=True)
    with pytest.raises(PolicyPipelineError, match="scope metadata is required") as error:
        pipeline.run_sync(_events(), idempotency_key="unscoped-fallback")
    assert "tenant-a" not in str(error.value)
