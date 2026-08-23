"""3F2-1: deterministic Process Reward labels and training signals."""
import math

import pytest

from agent.engine.reward.contracts import ProcessRewardSignal
from agent.intelligence.policy.process_reward import (
    ProcessRewardError,
    REWARD_MODEL_SOURCE,
    RULE_SOURCE,
    RULE_VERSION,
    RewardModelUnavailable,
    materialize_process_reward,
)


def _trajectory(**overrides):
    value = {
        "tenant_id": "tenant-1",
        "env": "sim",
        "trajectory_id": "trajectory-1",
        "steps": [
            {
                "step_id": "step-a", "action_label": "inspect_order",
                "status": "success", "result": {"status": "shipped"},
            },
            {
                "step_id": "step-b", "action_label": "refund_order",
                "status": "failed", "error": "approval required",
            },
        ],
    }
    value.update(overrides)
    return value


async def test_rules_require_explicit_fallback_and_emit_reconstructible_labels():
    with pytest.raises(RewardModelUnavailable, match="explicitly"):
        await materialize_process_reward(_trajectory())

    result = await materialize_process_reward(
        _trajectory(), allow_rule_fallback=True, spec_key="process-v1", reward_version=2)

    assert result.source == RULE_SOURCE
    assert result.source_version == RULE_VERSION
    assert [step.reward for step in result.steps] == [1.0, -1.0]
    assert result.total_reward == sum(step.reward for step in result.steps) == 0.0
    assert result.result_id.startswith("process-reward-")
    assert result.lineage["tenant_id"] == "tenant-1"
    assert result.lineage["env"] == "sim"
    assert result.lineage["spec_key"] == "process-v1"
    assert result.lineage["reward_version"] == 2
    assert result.lineage["content_hash"]
    assert set(result.evidence["steps"]) == {"step-a", "step-b"}
    assert result.training_signals[0]["action_label"] == "inspect_order"
    assert result.training_signals[1]["source_version"] == RULE_VERSION


@pytest.mark.asyncio
async def test_rule_result_is_deterministic_and_3f1_tool_use_compatible():
    source = _trajectory(instruction="Check and refund", final_response="done")
    first = await materialize_process_reward(source, allow_rule_fallback=True)
    second = await materialize_process_reward(source, allow_rule_fallback=True)
    record = first.to_dataset_record(dataset_type="tool_use", trajectory=source)

    assert first.result_id == second.result_id
    assert first.lineage == second.lineage
    assert [step["action_label"] for step in record["steps"]] == [
        "inspect_order", "refund_order"]
    assert [step["reward"] for step in record["steps"]] == [1.0, -1.0]


class _RewardModel:
    async def __call__(self, step_id, step):
        return ProcessRewardSignal(
            step_id=step_id,
            step_kind="tool",
            value=0.25 if step_id == "step-a" else 0.75,
            rationale="model evidence",
            spec_key="rm-process",
            reward_version=4,
        )


@pytest.mark.asyncio
async def test_injected_reward_model_matches_process_provider_contract():
    result = await materialize_process_reward(
        _trajectory(), reward_model=_RewardModel(), source_version="rm-v4")

    assert result.source == REWARD_MODEL_SOURCE
    assert result.source_version == "rm-v4"
    assert [step.reward for step in result.steps] == [0.25, 0.75]
    assert all(step.spec_key == "rm-process" for step in result.steps)
    assert all(step.reward_version == 4 for step in result.steps)
    assert result.training_signals[0]["source"] == REWARD_MODEL_SOURCE


@pytest.mark.asyncio
async def test_provider_unavailable_can_fallback_but_malformed_output_cannot():
    async def unavailable(_step_id, _step):
        raise TimeoutError("RM timeout")

    fallback = await materialize_process_reward(
        _trajectory(), reward_model=unavailable, allow_rule_fallback=True)
    assert fallback.source == RULE_SOURCE
    assert {step.source for step in fallback.steps} == {RULE_SOURCE}

    async def malformed(_step_id, _step):
        return {"value": "not-a-number", "spec_key": "rm", "reward_version": 1}

    with pytest.raises(ProcessRewardError, match="malformed|numeric"):
        await materialize_process_reward(
            _trajectory(), reward_model=malformed, allow_rule_fallback=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("change, message", [
    ({"steps": []}, "non-empty steps"),
    ({"tenant_id": ""}, "tenant_id"),
    ({"env": "staging"}, "unsupported env"),
    ({"steps": [{"result": "ok"}]}, "action_label"),
    ({"steps": [{"action_label": "x"}]}, "evidence"),
])
async def test_missing_trajectory_contract_fails_loud(change, message):
    source = _trajectory(**change)
    with pytest.raises(ProcessRewardError, match=message):
        await materialize_process_reward(source, allow_rule_fallback=True)


@pytest.mark.asyncio
async def test_cross_tenant_env_and_nonfinite_rule_output_fail_loud():
    with pytest.raises(ProcessRewardError, match="another tenant"):
        await materialize_process_reward(
            _trajectory(steps=[{
                "step_id": "step-a", "action_label": "inspect",
                "tenant_id": "tenant-2", "result": "x",
            }]), allow_rule_fallback=True)
    with pytest.raises(ProcessRewardError, match="another env"):
        await materialize_process_reward(
            _trajectory(steps=[{
                "step_id": "step-a", "action_label": "inspect",
                "env": "prod", "result": "x",
            }]), allow_rule_fallback=True)
    with pytest.raises(ProcessRewardError, match="finite"):
        await materialize_process_reward(
            _trajectory(), allow_rule_fallback=True,
            rule_scorer=lambda _step: math.nan)


@pytest.mark.asyncio
async def test_dataset_record_carries_action_label_and_reward_without_runtime_serving():
    source = _trajectory(instruction="Check and refund", final_response="done")
    result = await materialize_process_reward(source, allow_rule_fallback=True)
    record = result.to_dataset_record(dataset_type="tool_use", trajectory=source)

    assert record["trajectory_id"] == "trajectory-1"
    assert record["process_reward_source"] == RULE_SOURCE
    assert [step["action_label"] for step in record["steps"]] == [
        "inspect_order", "refund_order"]
    assert [step["reward"] for step in record["steps"]] == [1.0, -1.0]
    with pytest.raises(ProcessRewardError, match="unsupported policy"):
        result.to_dataset_record(dataset_type="bandit", trajectory=source)
