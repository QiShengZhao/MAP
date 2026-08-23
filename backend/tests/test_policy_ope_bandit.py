"""3F0-1/3F0-2 offline OPE and contextual-bandit contracts."""

import pytest

from agent.intelligence.policy.bandit import BanditError, ContextualBandit
from agent.intelligence.policy.ope import OPEError, OffPolicyEvaluator


EVENTS = [
    {"tenant_id": "tenant-a", "env": "sim", "context": {"x": 1},
     "action": "keep", "reward": 1.0, "propensity": 0.5},
    {"tenant_id": "tenant-a", "env": "sim", "context": {"x": 2},
     "action": "change", "reward": 0.0, "propensity": 0.5},
]


def test_ips_and_snips_offline_replay_with_eval_registry_payload():
    evaluator = OffPolicyEvaluator(
        tenant_id="tenant-a", env="sim", policy_version="policy-v2",
        suite_key="ope-suite", candidate_id="candidate-1")
    ips = evaluator.ips(EVENTS, lambda _context: "keep")
    snips = evaluator.snips(EVENTS, lambda _context: "keep")
    assert ips.estimate == pytest.approx(1.0)
    assert snips.estimate == pytest.approx(1.0)
    assert snips.support_count == 1
    assert snips.effective_sample_size == pytest.approx(1.0)
    payload = snips.registry_payload
    assert payload["tenant_id"] == "tenant-a"
    assert payload["trigger"] == "ope"
    assert payload["candidate_id"] == "candidate-1"
    assert payload["pass_rate"] == pytest.approx(1.0)
    assert payload["gate_passed"] is None


@pytest.mark.parametrize("propensity", [None, 0, -0.1, 1.1, float("nan")])
def test_ope_behavior_propensity_is_required_and_bounded(propensity):
    row = dict(EVENTS[0], propensity=propensity)
    with pytest.raises(OPEError, match="propensity"):
        OffPolicyEvaluator(tenant_id="tenant-a", env="sim").ips(
            [row], lambda _context: "keep")


def test_ope_fails_loud_on_scope_or_missing_support():
    evaluator = OffPolicyEvaluator(tenant_id="tenant-a", env="sim")
    with pytest.raises(OPEError, match="tenant_id and env"):
        evaluator.ips([dict(EVENTS[0], tenant_id="tenant-b")],
                      lambda _context: "keep")
    with pytest.raises(OPEError, match="no target-policy support"):
        evaluator.snips(EVENTS, lambda _context: "never")


class _Signals:
    version = "signals-v3"

    def features(self, context):
        return {"signal.x": float(context["x"]), "bias": 1.0}


class _SensitiveSignals:
    version = "signals-sensitive"

    def __init__(self, name):
        self.name = name

    def features(self, _context):
        return {self.name: 1.0}


def _bandit(**overrides):
    values = dict(
        tenant_id="tenant-a", env="sim", actions=("keep", "change"),
        feature_adapter=_Signals(), seed=7, policy_version=3,
        epsilon=0.25, learning_rate=0.1)
    values.update(overrides)
    return ContextualBandit(**values)


def test_contextual_bandit_is_seed_deterministic_and_emits_propensity():
    one, two = _bandit(), _bandit()
    first = [one.select({"x": i}) for i in range(4)]
    second = [two.select({"x": i}) for i in range(4)]
    assert [(row.action, row.propensity) for row in first] == [
        (row.action, row.propensity) for row in second]
    assert all(0 < row.propensity <= 1 for row in first)
    assert all(row.tenant_id == "tenant-a" and row.env == "sim" for row in first)


def test_contextual_bandit_snapshot_rollback_and_candidate_contract():
    bandit = _bandit(epsilon=0.0)
    snapshot = bandit.snapshot()
    decision = bandit.select({"x": 2})
    bandit.observe(decision, 1.0)
    changed = bandit.state()
    assert changed["state_version"] > snapshot.state_version
    bandit.rollback(snapshot)
    assert bandit.state()["state_version"] == snapshot.state_version
    assert bandit.state()["counts"] == dict(snapshot.counts)
    replayed = bandit.select({"x": 2})
    assert replayed.action == decision.action
    assert replayed.propensity == decision.propensity

    candidate = bandit.to_optimization_candidate()
    assert candidate.payload["serving_enabled"] is False
    assert candidate.payload["tenant_id"] == "tenant-a"
    assert candidate.params == {"policy_version": "3"}


def test_contextual_bandit_rejects_cross_scope_rollback_and_invalid_features():
    bandit = _bandit()
    bad = ContextualBandit(tenant_id="tenant-a", env="sim", actions=("a",),
                          feature_adapter=lambda _ctx: {}, seed=1)
    with pytest.raises(BanditError, match="feature adapter"):
        bad.select({"x": 1})
    snapshot = bandit.snapshot()
    other = _bandit(tenant_id="tenant-b")
    with pytest.raises(BanditError, match="scope/version"):
        other.rollback(snapshot)


@pytest.mark.parametrize("feature_name", [
    "secret_token", "Authorization", "api-key", "X-API-Key", "PRIVATE_KEY", "cookie_value",
])
def test_contextual_bandit_rejects_sensitive_feature_names_even_when_finite(feature_name):
    bandit = _bandit(feature_adapter=_SensitiveSignals(feature_name))
    with pytest.raises(BanditError, match="sensitive feature name") as error:
        bandit.select({"x": 1})
    assert feature_name not in str(error.value)
