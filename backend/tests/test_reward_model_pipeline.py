"""3E6-1 Preference → Reward Model pipeline contracts."""

from dataclasses import dataclass

import pytest

from agent.intelligence.reward_model.pipeline import (
    RewardEvaluation,
    RewardModelPipeline,
    RewardPipelineError,
)


@dataclass
class _Pair:
    id: str
    tenant_id: str = "tenant-1"
    env: str = "sim"
    consent_scope: str = "shared_models"
    chosen_decision_id: str = "chosen-1"
    rejected_decision_id: str = "rejected-1"
    status: str = "paired"
    lineage: dict = None

    def __post_init__(self):
        if self.lineage is None:
            self.lineage = {"trajectory_id": f"trajectory:{self.id}"}


class _Adapter:
    def __init__(self, status="submitted"):
        self.status = status
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return type("Submission", (), {
            "mode": "fake", "status": self.status, "training_id": "training-1",
            "artifact_uri": "s3://models/reward/training-1", "model_ref": "rm-v1",
            "content_hash": "a" * 64,
        })()


def _evaluate(**overrides):
    values = dict(
        eval_suite_id="reward-eval-v1", benchmark_name="reward-regression",
        metric_name="pairwise_accuracy", passed=True, score=0.92,
        threshold=0.90, evidence={"run_id": "eval-run-1"})
    values.update(overrides)
    return RewardEvaluation(**values)


def _pipeline(adapter=None, evaluator=None):
    return RewardModelPipeline(
        trainer_adapter=adapter or _Adapter(),
        evaluator=evaluator or (lambda _dataset, _training: _evaluate()),
    )


def test_pipeline_runs_five_stages_and_registers_non_routable_reward_model():
    adapter = _Adapter()
    result = _pipeline(adapter).run(
        tenant_id="tenant-1", env="sim", pairs=[_Pair("pair-1"), _Pair("pair-2")],
        base_model="base-policy-v1", eval_suite_id="reward-eval-v1",
        dataset_version_id="reward-dataset-v1", config={"epochs": 1},
        seed=7, code_version="git:abc")

    assert result.stage_names == (
        "preference_data", "reward_dataset", "rm_training",
        "reward_evaluation", "rm_registry")
    assert result.dataset.tenant_id == result.training.tenant_id == "tenant-1"
    assert result.dataset.env == result.training.env == "sim"
    assert result.registry.model_type == "reward"
    assert result.registry.version == 1
    assert result.registry.is_routable is False
    assert result.registry.lineage["dataset_version_id"] == "reward-dataset-v1"
    assert result.registry.lineage["training_id"] == "training-1"
    assert result.registry.lineage["eval_suite_id"] == "reward-eval-v1"
    assert adapter.requests[0].dataset_version_id == "reward-dataset-v1"


def test_pipeline_requires_explicit_consent_and_same_tenant_environment():
    with pytest.raises(RewardPipelineError, match="consent"):
        _pipeline().run(
            tenant_id="tenant-1", env="sim", pairs=[_Pair("p", consent_scope="none")],
            base_model="base", eval_suite_id="suite", dataset_version_id="ds",
            config={}, seed=1, code_version="git:x")
    with pytest.raises(RewardPipelineError, match="tenant"):
        _pipeline().run(
            tenant_id="tenant-1", env="sim", pairs=[_Pair("p", tenant_id="tenant-2")],
            base_model="base", eval_suite_id="suite", dataset_version_id="ds",
            config={}, seed=1, code_version="git:x")
    with pytest.raises(RewardPipelineError, match="env"):
        _pipeline().run(
            tenant_id="tenant-1", env="sim", pairs=[_Pair("p", env="prod")],
            base_model="base", eval_suite_id="suite", dataset_version_id="ds",
            config={}, seed=1, code_version="git:x")


@pytest.mark.parametrize("changes, message", [
    ({"chosen_decision_id": "same", "rejected_decision_id": "same"}, "chosen"),
    ({"status": "rejected_only"}, "paired"),
    ({"consent_scope": "absent"}, "consent"),
    ({"lineage": {}}, "lineage"),
])
def test_invalid_preference_data_fails_before_adapter(changes, message):
    adapter = _Adapter()
    pair = _Pair("bad", **changes)
    with pytest.raises(RewardPipelineError, match=message):
        _pipeline(adapter).run(
            tenant_id="tenant-1", env="sim", pairs=[pair], base_model="base",
            eval_suite_id="suite", dataset_version_id="ds", config={}, seed=1,
            code_version="git:x")
    assert adapter.requests == []


@pytest.mark.parametrize("changes, message", [
    ({"passed": False}, "evaluation"),
    ({"evidence": {}}, "evidence"),
    ({"threshold": None}, "threshold"),
    ({"score": 0.1}, "threshold"),
    ({"eval_suite_id": "other-suite"}, "EvalSuite"),
])
def test_failed_reward_evaluation_is_fail_closed(changes, message):
    adapter = _Adapter()
    with pytest.raises(RewardPipelineError, match=message):
        _pipeline(adapter, evaluator=lambda _dataset, _training:
                  _evaluate(**changes)).run(
            tenant_id="tenant-1", env="sim", pairs=[_Pair("pair-1")],
            base_model="base", eval_suite_id="reward-eval-v1",
            dataset_version_id="ds", config={}, seed=1, code_version="git:x")


def test_training_adapter_failure_never_reaches_evaluation():
    evaluated = []
    with pytest.raises(RewardPipelineError, match="training"):
        _pipeline(_Adapter(status="failed"),
                  evaluator=lambda *_: evaluated.append(True)).run(
            tenant_id="tenant-1", env="sim", pairs=[_Pair("pair-1")],
            base_model="base", eval_suite_id="suite", dataset_version_id="ds",
            config={}, seed=1, code_version="git:x")
    assert evaluated == []
