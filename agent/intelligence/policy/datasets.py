"""Tool-use and planning dataset materialization (3F1-2).

The module is an independent policy/data boundary.  It consumes the frozen
3E schema registry and emits the existing ``RawSample`` shape for
``DatasetFactory``; it does not add another schema, ORM table, migration, or
bandit implementation.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from agent.intelligence.dataset.factory import RawSample
from agent.intelligence.dataset.types import DatasetSchemaError, validate_dataset_payload


class PolicyDatasetError(ValueError):
    """A trajectory cannot be safely materialized into policy data."""


class HeldOutLeakageError(PolicyDatasetError):
    """A trajectory identity appears in both training and held-out data."""


ENVS = frozenset({"sim", "prod"})
CONSENT_SCOPES = frozenset({"none", "own_models", "shared_models", "absent"})
SPLITS = frozenset({"train", "eval", "test", "validation", "held_out"})
SUCCESS_STATUSES = frozenset({"success", "successful", "passed", "succeeded", "completed"})
FAILURE_STATUSES = frozenset({"failed", "failure", "error", "cancelled"})


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _records(records: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    if isinstance(records, Mapping):
        records = (records,)
    result = tuple(records)
    if not result or any(not isinstance(record, Mapping) for record in result):
        raise PolicyDatasetError("trajectory records must be non-empty objects")
    return result


def _get(record: Mapping[str, Any], key: str, default: Any = None) -> Any:
    value = record.get(key, default)
    top_level_present = key in record and value is not None
    nested = record.get("metadata")
    if isinstance(nested, Mapping) and key in nested:
        nested_value = nested[key]
        if top_level_present and value != nested_value:
            raise PolicyDatasetError(f"conflicting source field: {key}")
        if not top_level_present:
            value = nested_value
    return value


def _text(record: Mapping[str, Any], key: str, *, required: bool = True) -> str:
    value = _get(record, key)
    if not isinstance(value, str) or not value.strip():
        if required:
            raise PolicyDatasetError(f"{key} is required")
        return ""
    return value.strip()


def _governance(record: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    tenant_id = _text(record, "tenant_id")
    env = _text(record, "env")
    consent_scope = _text(record, "consent_scope")
    if env not in ENVS:
        raise PolicyDatasetError(f"unsupported env: {env!r}")
    if consent_scope not in CONSENT_SCOPES:
        raise PolicyDatasetError(f"unsupported consent_scope: {consent_scope!r}")
    trajectory_id = _text(record, "trajectory_id", required=False)
    if not trajectory_id:
        trajectory_id = _text(record, "id")
    split = _get(record, "split", "train")
    if not isinstance(split, str) or split not in SPLITS:
        raise PolicyDatasetError(f"unsupported split: {split!r}")
    return tenant_id, env, consent_scope, trajectory_id, split


def _status(record: Mapping[str, Any]) -> str:
    success = _get(record, "success")
    if success is True:
        return "success"
    if success is False:
        return "failed"
    value = _get(record, "status", _get(record, "outcome"))
    if not isinstance(value, str) or not value.strip():
        raise PolicyDatasetError("trajectory success/status is required")
    value = value.strip().lower()
    if value in SUCCESS_STATUSES:
        return "success"
    if value in FAILURE_STATUSES:
        return "failed"
    raise PolicyDatasetError(f"unknown trajectory status: {value!r}")


def _raw_steps(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    value = _get(record, "steps")
    if value is None:
        value = _get(record, "events")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        raise PolicyDatasetError("trajectory requires a non-empty steps/events list")
    if any(not isinstance(step, Mapping) for step in value):
        raise PolicyDatasetError("trajectory steps/events must be objects")
    return [dict(step) for step in value]


def _step_value(step: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in step and step[key] is not None:
            return step[key]
    return None


def _tool_steps(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    available = _get(record, "available_tools", ())
    if available is not None and (not isinstance(available, Sequence) or isinstance(available, (str, bytes))):
        raise PolicyDatasetError("available_tools must be a sequence")
    if available is not None and any(
            not isinstance(tool_name, str) or not tool_name.strip()
            for tool_name in available):
        raise PolicyDatasetError("available_tools must contain non-empty names")
    for index, raw in enumerate(_raw_steps(record)):
        action_label = _step_value(raw, "action_label", "action", "label")
        tool = _step_value(raw, "tool", "tool_name", "name")
        arguments = _step_value(raw, "arguments", "args", "tool_arguments")
        result = _step_value(raw, "result", "output", "tool_result", "error")
        if not isinstance(action_label, str) or not action_label.strip():
            raise PolicyDatasetError(f"tool step {index} requires action_label")
        if not isinstance(tool, str) or not tool.strip():
            raise PolicyDatasetError(f"tool step {index} requires tool")
        if not isinstance(arguments, Mapping):
            raise PolicyDatasetError(f"tool step {index} requires mapping arguments")
        if result is None:
            raise PolicyDatasetError(f"tool step {index} requires result or error")
        if available and tool not in available:
            raise PolicyDatasetError(f"tool step {index} uses unavailable tool: {tool!r}")
        output.append({
            "action_label": action_label.strip(), "tool": tool.strip(),
            "arguments": dict(arguments), "result": result,
        })
    return output


def _planning_steps(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for index, raw in enumerate(_raw_steps(record)):
        action_label = _step_value(raw, "action_label", "action", "label")
        if not isinstance(action_label, str) or not action_label.strip():
            raise PolicyDatasetError(f"planning step {index} requires action_label")
        output.append({"action_label": action_label.strip()})
    return output


def _quality(record: Mapping[str, Any], status: str) -> float:
    value = _get(record, "quality_score", 1.0 if status == "success" else 0.5)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
        raise PolicyDatasetError("quality_score must be between 0 and 1")
    return float(value)


def _declared_dataset_type(record: Mapping[str, Any]) -> str | None:
    """Read the optional source family marker and reject unknown values."""
    for key in ("dataset_type", "policy_type", "kind"):
        value = _get(record, key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise PolicyDatasetError(f"{key} must be a non-empty string")
        value = value.strip()
        if value not in {"tool_use", "planning"}:
            raise PolicyDatasetError(f"unsupported policy dataset type: {value!r}")
        return value
    return None


@dataclass(frozen=True)
class PolicySample:
    """Validated policy payload plus inherited governance and split metadata."""

    sample_id: str
    dataset_type: str
    payload: Mapping[str, Any]
    tenant_id: str
    env: str
    consent_scope: str
    trajectory_id: str
    split: str
    status: str
    quality_score: float

    def to_raw_sample(self) -> RawSample:
        return RawSample(
            sample_id=self.sample_id, tenant_id=self.tenant_id, env=self.env,
            source="trajectory", consent_scope=self.consent_scope,
            payload=self.payload, trajectory_id=self.trajectory_id,
            quality_score=self.quality_score, label_source="trajectory",
            retention="90d", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))

    def __getitem__(self, key: str) -> Any:
        return self.to_raw_sample().payload[key]


def _materialize_one(record: Mapping[str, Any], dataset_type: str) -> PolicySample:
    tenant_id, env, consent_scope, trajectory_id, split = _governance(record)
    status = _status(record)
    quality_score = _quality(record, status)
    if dataset_type == "tool_use":
        instruction = _text(record, "instruction", required=False) or _text(record, "prompt")
        final_response = _get(record, "final_response", _get(record, "response"))
        if not isinstance(final_response, str):
            if status == "failed":
                final_response = str(_get(record, "failure_reason", _get(record, "error", "failed")))
            else:
                raise PolicyDatasetError("final_response is required")
        payload: dict[str, Any] = {
            "instruction": instruction, "steps": _tool_steps(record),
            "final_response": final_response,
        }
        available = _get(record, "available_tools")
        if available is not None:
            payload["available_tools"] = list(available)
        payload["trajectory_id"] = trajectory_id
    elif dataset_type == "planning":
        goal = _text(record, "goal", required=False) or _text(record, "instruction", required=False) or _text(record, "task")
        outcome = _get(record, "outcome")
        if not isinstance(outcome, str) or not outcome.strip():
            outcome = "completed" if status == "success" else str(_get(record, "failure_reason", "failed"))
        payload = {"goal": goal, "steps": _planning_steps(record), "outcome": outcome}
        constraints = _get(record, "constraints")
        if constraints is not None:
            payload["constraints"] = constraints
        payload["trajectory_id"] = trajectory_id
    else:
        raise PolicyDatasetError(f"unsupported policy dataset type: {dataset_type!r}")
    try:
        validate_dataset_payload(dataset_type, payload)
    except DatasetSchemaError as exc:
        raise PolicyDatasetError(str(exc)) from exc
    identity = {"dataset_type": dataset_type, "tenant_id": tenant_id,
                "env": env, "consent_scope": consent_scope,
                "trajectory_id": trajectory_id, "split": split,
                "status": status, "payload": payload}
    return PolicySample(
        sample_id=f"{dataset_type}-{_digest(identity)}", dataset_type=dataset_type,
        payload=payload, tenant_id=tenant_id, env=env,
        consent_scope=consent_scope, trajectory_id=trajectory_id,
        split=split, status=status, quality_score=quality_score)


def _materialize(records: Mapping[str, Any] | Sequence[Mapping[str, Any]], dataset_type: str) -> tuple[PolicySample, ...]:
    source = _records(records)
    for record in source:
        declared_type = _declared_dataset_type(record)
        if declared_type is not None and declared_type != dataset_type:
            raise PolicyDatasetError(
                f"trajectory declares {declared_type!r}, not {dataset_type!r}")
    output = tuple(_materialize_one(record, dataset_type) for record in source)
    seen: dict[tuple[str, str, str], str] = {}
    for sample in output:
        key = (sample.tenant_id, sample.env, sample.trajectory_id)
        previous_split = seen.get(key)
        if previous_split is not None:
            if previous_split != sample.split and "held_out" in {previous_split, sample.split}:
                raise HeldOutLeakageError(
                    f"held-out trajectory appears in another split: {sample.trajectory_id!r}")
            raise PolicyDatasetError(f"duplicate trajectory in {dataset_type}: {sample.trajectory_id}")
        seen[key] = sample.split
    return output


def materialize_tool_use(records: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[PolicySample, ...]:
    """Build schema-validated tool-use samples from success/failure trajectories."""
    return _materialize(records, "tool_use")


def materialize_planning(records: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[PolicySample, ...]:
    """Build schema-validated planning samples from success/failure trajectories."""
    return _materialize(records, "planning")


def materialize_policy_datasets(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, tuple[PolicySample, ...]]:
    """Materialize both families and reject train/held-out trajectory overlap.

    A source may declare ``dataset_type`` (or the legacy aliases ``kind`` and
    ``policy_type``) when a batch mixes tool-use and planning trajectories.  A
    typed record is materialized only for that family, while an untyped batch
    retains the useful compatibility behavior of materializing both families.
    """
    source = _records(records)
    declared: dict[str, list[Mapping[str, Any]]] = {
        "tool_use": [], "planning": [], "untyped": []}
    for record in source:
        dataset_type = _declared_dataset_type(record)
        if dataset_type is None:
            declared["untyped"].append(record)
        else:
            declared[dataset_type].append(record)

    if declared["untyped"] and (declared["tool_use"] or declared["planning"]):
        raise PolicyDatasetError(
            "mixed typed and untyped policy trajectory records are ambiguous")
    if declared["untyped"]:
        tool_samples = materialize_tool_use(declared["untyped"])
        planning_samples = materialize_planning(declared["untyped"])
    else:
        tool_samples = materialize_tool_use(declared["tool_use"]) if declared["tool_use"] else ()
        planning_samples = materialize_planning(declared["planning"]) if declared["planning"] else ()
    samples = tool_samples + planning_samples
    by_trajectory: dict[tuple[str, str, str], set[str]] = {}
    for sample in samples:
        key = (sample.tenant_id, sample.env, sample.trajectory_id)
        by_trajectory.setdefault(key, set()).add(sample.split)
    for key, splits in by_trajectory.items():
        if "held_out" in splits and len(splits) > 1:
            raise HeldOutLeakageError(
                f"held-out trajectory appears in another split: {key[2]!r}")
    return {
        "tool_use": tuple(sample for sample in samples if sample.dataset_type == "tool_use"),
        "planning": tuple(sample for sample in samples if sample.dataset_type == "planning"),
    }


def factory_samples(
    dataset_type: str,
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[RawSample, ...]:
    """Return ``RawSample`` values ready for ``DatasetFactory.build``."""
    if dataset_type == "tool_use":
        samples = materialize_tool_use(records)
    elif dataset_type == "planning":
        samples = materialize_planning(records)
    else:
        raise PolicyDatasetError(f"unsupported policy dataset type: {dataset_type!r}")
    return tuple(sample.to_raw_sample() for sample in samples)


__all__ = [
    "HeldOutLeakageError", "PolicyDatasetError", "PolicySample", "SPLITS",
    "factory_samples", "materialize_planning", "materialize_policy_datasets",
    "materialize_tool_use",
]
