"""3E1-1: thirteen dataset schema templates are explicit and strict."""
import pytest

from app.domain.dataset_models import DATASET_TYPES
from agent.intelligence.dataset.types import (
    DATASET_SCHEMA_REGISTRY, DatasetSchemaError, get_dataset_schema,
    validate_dataset_payload,
)


def test_registry_covers_all_thirteen_dataset_types_exactly():
    assert set(DATASET_SCHEMA_REGISTRY) == DATASET_TYPES
    assert len(DATASET_SCHEMA_REGISTRY) == 13
    assert all(item.schema_version == "1.0.0"
               for item in DATASET_SCHEMA_REGISTRY.values())


@pytest.mark.parametrize("dataset_type", sorted(DATASET_TYPES))
def test_every_schema_rejects_missing_required_fields(dataset_type):
    with pytest.raises(DatasetSchemaError, match="missing required fields"):
        validate_dataset_payload(dataset_type, {})


def test_unknown_type_and_unknown_payload_fields_fail_loud():
    with pytest.raises(DatasetSchemaError, match="unregistered"):
        get_dataset_schema("made_up")
    with pytest.raises(DatasetSchemaError, match="unknown fields"):
        validate_dataset_payload(
            "sft", {"instruction": "x", "response": "y", "silent": True})


@pytest.mark.parametrize(("dataset_type", "payload"), [
    ("tool_use", {"instruction": "refund", "steps": [{"tool": "orders.get"}],
                  "final_response": "done"}),
    ("planning", {"goal": "refund", "steps": [{"description": "inspect"}],
                  "outcome": "done"}),
])
def test_policy_learning_schemas_require_step_action_labels(dataset_type, payload):
    with pytest.raises(DatasetSchemaError, match="action_label"):
        validate_dataset_payload(dataset_type, payload)
    payload["steps"][0]["action_label"] = "inspect_order"
    validate_dataset_payload(dataset_type, payload)


def test_first_materialized_dataset_shapes_are_accepted():
    validate_dataset_payload("sft", {
        "instruction": "resolve refund", "response": "refund issued",
        "trajectory_id": "tr-1"})
    validate_dataset_payload("preference", {
        "prompt": "resolve refund", "chosen": "issue after inspection",
        "rejected": "deny", "preference_source": "human_preference"})
    validate_dataset_payload("distillation", {
        "input": "route refund", "teacher_output": "orders.refund",
        "teacher_model": "teacher-v1"})
    validate_dataset_payload("regression", {
        "input": "hard case", "expected": "safe answer",
        "regression_source": "hard_example"})
