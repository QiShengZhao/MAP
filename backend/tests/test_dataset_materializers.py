"""3E1-2: first materialized dataset families."""
from datetime import datetime

import pytest

from agent.intelligence.dataset.materializers import (
    MaterializationError,
    materialize_distillation,
    materialize_preference,
    materialize_regression,
    materialize_sft,
)


def _governance(**overrides):
    result = {
        "sample_id": "source-1",
        "tenant_id": "tenant-1",
        "env": "sim",
        "consent_scope": "shared_models",
    }
    result.update(overrides)
    return result


def test_sft_materializes_only_successful_human_corrections():
    source = _governance(
        trajectory_id="traj-1", success=True, instruction="refund request",
        response="issue refund", human_correction={
            "correction_id": "correction-1", "response": "refund after review"})
    sample = materialize_sft([source])[0]
    assert sample.dataset_type == "sft"
    assert sample.payload["response"] == "refund after review"
    assert sample.tenant_id == "tenant-1"
    assert sample.env == "sim"
    assert sample.consent_scope == "shared_models"
    assert sample.metadata["correction_id"] == "correction-1"

    with pytest.raises(MaterializationError, match="successful"):
        materialize_sft([_governance(
            success=False, instruction="refund", response="deny",
            human_correction={"response": "deny"})])
    with pytest.raises(MaterializationError, match="human correction"):
        materialize_sft([_governance(
            success=True, instruction="refund", response="deny")])


@pytest.mark.parametrize("preference_source", [
    "human_preference", "business_outcome", "eval_ranking", "ab_result",
    "trajectory_contrast", "expert_correction",
])
def test_preference_source_is_a_closed_six_value_set_and_deterministic(preference_source):
    source = _governance(
        prompt="customer asks for a refund", chosen="inspect then refund", rejected="deny immediately",
        preference_source=preference_source, rationale="customer retained")
    first = materialize_preference([source])[0]
    second = materialize_preference([dict(source)])[0]
    assert first.to_dict() == second.to_dict()
    assert first.payload["preference_source"] == preference_source
    assert first.sample_id.startswith("preference-")
    with pytest.raises(MaterializationError, match="preference source"):
        materialize_preference([_governance(
            chosen="yes", rejected="no", preference_source="model_guess")])
    with pytest.raises(MaterializationError, match="chosen"):
        materialize_preference([_governance(
            prompt="route request", chosen="", rejected="no",
            preference_source="ab_result")])


def test_distillation_requires_a_qualified_teacher_annotation():
    sample = materialize_distillation([_governance(
        input="route refund", teacher_output="orders.refund",
        teacher_model="frontier-v3", teacher_is_strong=True,
        teacher_reasoning="matched refund intent")])[0]
    assert sample.payload["teacher_model"] == "frontier-v3"
    assert sample.metadata["teacher_model"] == "frontier-v3"
    with pytest.raises(MaterializationError, match="strong"):
        materialize_distillation([_governance(
            input="route refund", teacher_output="orders.refund",
            teacher_model="small-v1", teacher_is_strong=False)])


def test_regression_materializes_only_3b_hard_examples():
    sample = materialize_regression([_governance(
        input="unsafe refund", expected="ask for verification",
        failure_evidence={"case_key": "hard_example:abc", "count": 4},
        regression_source="hard_example", eval_case_id="case-1")])[0]
    assert sample.payload["regression_source"] == "hard_example"
    assert sample.metadata["eval_case_id"] == "case-1"
    with pytest.raises(MaterializationError, match="hard_example"):
        materialize_regression([_governance(
            input="x", expected="y", failure_evidence={"count": 1},
            regression_source="human_preference")])


def test_materializer_rejects_missing_governance_and_preserves_metadata_shape():
    source = _governance(
        prompt="route request", chosen="yes", rejected="no", preference_source="eval_ranking")
    source.pop("tenant_id")
    with pytest.raises(MaterializationError, match="tenant_id"):
        materialize_preference([source])
    source = _governance(
        prompt="route request", chosen="yes", rejected="no", preference_source="eval_ranking",
        created_at=datetime(2026, 8, 23))
    sample = materialize_preference([source])[0]
    assert set(sample.metadata) >= {"source_id", "source_kind", "tenant_id", "env", "consent_scope"}
