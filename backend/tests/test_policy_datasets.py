"""3F1-2: first tool-use and planning policy dataset materialization."""
from copy import deepcopy

import pytest

from agent.intelligence.policy.datasets import (
    HeldOutLeakageError,
    PolicyDatasetError,
    factory_samples,
    materialize_planning,
    materialize_policy_datasets,
    materialize_tool_use,
)


def _tool(**overrides):
    record = {
        "tenant_id": "tenant-1",
        "env": "sim",
        "consent_scope": "shared_models",
        "trajectory_id": "tool-1",
        "split": "train",
        "success": True,
        "instruction": "Find the order status",
        "steps": [{
            "action_label": "lookup_order",
            "tool": "orders.lookup",
            "arguments": {"order_id": "o-1"},
            "result": {"status": "shipped"},
        }],
        "final_response": "The order has shipped.",
    }
    record.update(overrides)
    return record


def _planning(**overrides):
    record = {
        "tenant_id": "tenant-1",
        "env": "sim",
        "consent_scope": "own_models",
        "trajectory_id": "plan-1",
        "split": "train",
        "status": "success",
        "goal": "Prepare a release checklist",
        "steps": [
            {"action_label": "inspect_changes", "extra": "ignored"},
            {"action_label": "run_checks"},
        ],
        "outcome": "checklist ready",
    }
    record.update(overrides)
    return record


def test_tool_use_materializes_success_steps_and_factory_shape():
    sample = materialize_tool_use(_tool())[0]

    assert sample.dataset_type == "tool_use"
    assert sample.payload == {
        "instruction": "Find the order status",
        "steps": [{
            "action_label": "lookup_order",
            "tool": "orders.lookup",
            "arguments": {"order_id": "o-1"},
            "result": {"status": "shipped"},
        }],
        "final_response": "The order has shipped.",
        "trajectory_id": "tool-1",
    }
    raw = sample.to_raw_sample()
    assert raw.source == "trajectory"
    assert raw.tenant_id == "tenant-1"
    assert raw.env == "sim"
    assert raw.consent_scope == "shared_models"
    assert raw.trajectory_id == "tool-1"


def test_failure_trajectory_gets_failure_outcome_and_deterministic_id():
    source = _tool(
        trajectory_id="tool-failure", success=False,
        steps=[{
            "action_label": "lookup_order",
            "tool": "orders.lookup",
            "arguments": {"order_id": "missing"},
            "error": "not found",
        }],
        final_response=None,
        failure_reason="order was not found",
    )
    first = materialize_tool_use(source)[0]
    second = materialize_tool_use(deepcopy(source))[0]

    assert first.sample_id == second.sample_id
    assert first.status == "failed"
    assert first.quality_score == 0.5
    assert first.payload["steps"][0]["result"] == "not found"
    assert first.payload["final_response"] == "order was not found"


def test_planning_materializes_only_action_labels_and_inherits_nested_governance():
    source = _planning(
        tenant_id=None, env=None, consent_scope=None,
        metadata={
            "tenant_id": "tenant-nested", "env": "prod",
            "consent_scope": "shared_models", "trajectory_id": "plan-nested",
            "split": "validation",
        },
        trajectory_id=None, split=None,
    )
    sample = materialize_planning(source)[0]

    assert sample.tenant_id == "tenant-nested"
    assert sample.env == "prod"
    assert sample.consent_scope == "shared_models"
    assert sample.split == "validation"
    assert sample.trajectory_id == "plan-nested"
    assert sample.payload["steps"] == [
        {"action_label": "inspect_changes"},
        {"action_label": "run_checks"},
    ]


def test_mixed_typed_batch_and_held_out_isolation():
    train = _tool(dataset_type="tool_use", trajectory_id="same-traj")
    held_out = _tool(
        dataset_type="tool_use", trajectory_id="same-traj", split="held_out")
    planning = _planning(dataset_type="planning")

    with pytest.raises(HeldOutLeakageError, match="same-traj"):
        materialize_policy_datasets([train, held_out, planning])

    result = materialize_policy_datasets([_tool(dataset_type="tool_use"), planning])
    assert len(result["tool_use"]) == 1
    assert len(result["planning"]) == 1


def test_factory_samples_are_dataset_factory_inputs_and_tenant_isolation_is_fail_loud():
    raw = factory_samples("planning", [_planning()])
    assert len(raw) == 1
    assert raw[0].payload["goal"] == "Prepare a release checklist"

    with pytest.raises(PolicyDatasetError, match="tenant_id"):
        materialize_planning([_planning(tenant_id=" ")])
    with pytest.raises(PolicyDatasetError, match="unsupported env"):
        materialize_planning([_planning(env="staging")])


@pytest.mark.parametrize("field", ["action_label", "tool", "arguments"])
def test_tool_trajectory_rejects_invalid_step_contract(field):
    source = _tool()
    source["steps"][0].pop(field)
    with pytest.raises(PolicyDatasetError, match="requires"):
        materialize_tool_use(source)


def test_unknown_family_and_unknown_tool_are_fail_loud():
    with pytest.raises(PolicyDatasetError, match="unsupported policy dataset type"):
        materialize_policy_datasets([_tool(dataset_type="bandit")])
    with pytest.raises(PolicyDatasetError, match="unavailable tool"):
        materialize_tool_use(_tool(available_tools=["orders.get"]))
