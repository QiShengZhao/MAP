"""Versioned schema templates for all phase-3 dataset kinds (3E1-1)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from agent.domain.dataset_models import DATASET_TYPES


class DatasetSchemaError(ValueError):
    """A dataset payload does not conform to its registered template."""


@dataclass(frozen=True)
class DatasetSchemaTemplate:
    dataset_type: str
    schema_version: str
    required_fields: tuple[str, ...]
    optional_fields: tuple[str, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        if self.dataset_type not in DATASET_TYPES:
            raise DatasetSchemaError(f"unknown dataset type: {self.dataset_type!r}")
        if not self.schema_version.strip() or not self.required_fields:
            raise DatasetSchemaError("schema_version and required_fields are required")
        fields = (*self.required_fields, *self.optional_fields)
        if any(not field.strip() for field in fields) or len(fields) != len(set(fields)):
            raise DatasetSchemaError("schema field names must be non-empty and unique")

    def validate(self, payload: Mapping[str, Any]) -> None:
        if not isinstance(payload, Mapping):
            raise DatasetSchemaError("dataset sample payload must be an object")
        missing = [field for field in self.required_fields
                   if field not in payload or payload[field] is None]
        if missing:
            raise DatasetSchemaError(
                f"{self.dataset_type} sample missing required fields: {missing}")
        allowed = set(self.required_fields) | set(self.optional_fields)
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise DatasetSchemaError(
                f"{self.dataset_type} sample has unknown fields: {unknown}")
        if self.dataset_type in {"tool_use", "planning"}:
            steps = payload.get("steps")
            if not isinstance(steps, list) or not steps:
                raise DatasetSchemaError(
                    f"{self.dataset_type} steps must be a non-empty list")
            for index, step in enumerate(steps):
                if not isinstance(step, Mapping) or not str(
                        step.get("action_label", "")).strip():
                    raise DatasetSchemaError(
                        f"{self.dataset_type} step {index} requires action_label")


def _template(dataset_type: str, required: tuple[str, ...],
              optional: tuple[str, ...] = (), description: str = "") -> DatasetSchemaTemplate:
    return DatasetSchemaTemplate(
        dataset_type=dataset_type, schema_version="1.0.0",
        required_fields=required, optional_fields=optional,
        description=description)


DATASET_SCHEMA_REGISTRY: dict[str, DatasetSchemaTemplate] = {
    "sft": _template("sft", ("instruction", "response"),
                     ("context", "trajectory_id", "correction_id")),
    "preference": _template(
        "preference", ("prompt", "chosen", "rejected", "preference_source"),
        ("chosen_id", "rejected_id", "rationale")),
    "tool_use": _template("tool_use", ("instruction", "steps", "final_response"),
                          ("available_tools", "trajectory_id")),
    "planning": _template("planning", ("goal", "steps", "outcome"),
                          ("constraints", "trajectory_id")),
    "agent_trajectory": _template(
        "agent_trajectory", ("trajectory_id", "events", "outcome"),
        ("run_id", "reward", "evaluation")),
    "failure": _template("failure", ("input", "failure_type", "failed_output"),
                         ("trajectory_id", "root_cause", "recovery")),
    "hard_example": _template(
        "hard_example", ("input", "expected", "failure_evidence"),
        ("trajectory_id", "eval_case_id", "difficulty")),
    "evaluation": _template("evaluation", ("input", "expected", "assertions"),
                            ("suite_id", "case_id", "domain")),
    "regression": _template(
        "regression", ("input", "expected", "regression_source"),
        ("eval_case_id", "failure_evidence", "baseline_version")),
    "reward": _template("reward", ("input", "output", "reward"),
                        ("reward_spec", "components", "trajectory_id")),
    "rag": _template("rag", ("query", "contexts", "answer"),
                     ("relevance_labels", "citations", "retrieval_trace")),
    "synthetic": _template(
        "synthetic", ("task", "response", "generator_model", "generator_version",
                      "generation_prompt", "generation_time", "quality_score"),
        ("scenario", "verification")),
    "distillation": _template(
        "distillation", ("input", "teacher_output", "teacher_model"),
        ("teacher_reasoning", "verification", "task_type")),
}


def get_dataset_schema(dataset_type: str) -> DatasetSchemaTemplate:
    try:
        return DATASET_SCHEMA_REGISTRY[dataset_type]
    except KeyError as exc:
        raise DatasetSchemaError(f"unregistered dataset type: {dataset_type!r}") from exc


def validate_dataset_payload(dataset_type: str, payload: Mapping[str, Any]) -> None:
    get_dataset_schema(dataset_type).validate(payload)
