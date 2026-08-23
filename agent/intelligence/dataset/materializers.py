"""First materialized Dataset Registry families (3E1-2).

This module is intentionally a pure boundary adapter: source records are
validated, governance is inherited, and the resulting payload is checked by
the frozen 3E1-1 schema registry.  It does not write ORM rows or add a second
schema authority.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Sequence

from agent.intelligence.dataset.types import (
    DatasetSchemaError,
    validate_dataset_payload,
)


PREFERENCE_SOURCES = frozenset({
    "human_preference", "business_outcome", "eval_ranking", "ab_result",
    "trajectory_contrast", "expert_correction",
})
CONSENT_SCOPES = frozenset({"none", "own_models", "shared_models", "absent"})
ENVS = frozenset({"sim", "prod"})


class MaterializationError(ValueError):
    """A source record is not eligible for the requested dataset family."""


def _canonical(value: Any) -> bytes:
    def default(item: Any) -> str:
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError(f"unsupported source value: {type(item)!r}")

    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=default,
    ).encode("utf-8")


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


@dataclass(frozen=True)
class MaterializedSample:
    """A deterministic, validated sample plus non-schema provenance metadata."""

    sample_id: str
    dataset_type: str
    payload: Mapping[str, Any]
    metadata: Mapping[str, Any]
    tenant_id: str
    env: str
    consent_scope: str

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "dataset_type": self.dataset_type,
            "payload": dict(self.payload),
            "metadata": dict(self.metadata),
            "tenant_id": self.tenant_id,
            "env": self.env,
            "consent_scope": self.consent_scope,
        }


def _records(records: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    if isinstance(records, Mapping):
        records = (records,)
    result = tuple(records)
    if any(not isinstance(record, Mapping) for record in result):
        raise MaterializationError("source records must be objects")
    return result


def _get(record: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """Read top-level governance first, accepting legacy metadata nesting."""
    value = record.get(key, default)
    nested = record.get("metadata")
    if isinstance(nested, Mapping) and key in nested:
        nested_value = nested[key]
        if value is not default and value != nested_value:
            raise MaterializationError(f"conflicting source field: {key}")
        if value is default:
            value = nested_value
    return value


def _text(record: Mapping[str, Any], key: str, *, required: bool = True) -> str:
    value = _get(record, key)
    if not isinstance(value, str) or not value.strip():
        if required:
            raise MaterializationError(f"{key} is required")
        return ""
    return value.strip()


def _governance(record: Mapping[str, Any]) -> tuple[str, str, str]:
    tenant_id = _text(record, "tenant_id")
    env = _text(record, "env")
    consent_scope = _text(record, "consent_scope")
    if env not in ENVS:
        raise MaterializationError(f"unsupported env: {env!r}")
    if consent_scope not in CONSENT_SCOPES:
        raise MaterializationError(f"unsupported consent_scope: {consent_scope!r}")
    return tenant_id, env, consent_scope


def _source_id(record: Mapping[str, Any]) -> str:
    for key in ("source_id", "sample_id", "id", "trajectory_id", "eval_case_id", "case_key"):
        value = _get(record, key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # Full canonical source is deterministic when upstream omitted an ID.
    return _hash(record)


def _sample(
    dataset_type: str, payload: Mapping[str, Any], record: Mapping[str, Any], *,
    source_kind: str, extra_metadata: Mapping[str, Any] | None = None,
) -> MaterializedSample:
    try:
        validate_dataset_payload(dataset_type, payload)
    except DatasetSchemaError as exc:
        raise MaterializationError(str(exc)) from exc
    tenant_id, env, consent_scope = _governance(record)
    source_id = _source_id(record)
    metadata: dict[str, Any] = {
        "source_id": source_id,
        "source_kind": source_kind,
        "tenant_id": tenant_id,
        "env": env,
        "consent_scope": consent_scope,
    }
    if extra_metadata:
        metadata.update({key: value for key, value in extra_metadata.items()
                         if value is not None})
    # Hash the canonical logical input, not object identity or wall-clock time.
    sample_digest = _hash({
        "source_id": source_id, "payload": payload, "metadata": metadata})
    sample_id = f"{dataset_type}-{sample_digest}"
    return MaterializedSample(
        sample_id=sample_id, dataset_type=dataset_type,
        payload=dict(payload), metadata=metadata,
        tenant_id=tenant_id, env=env, consent_scope=consent_scope)


def _successful(record: Mapping[str, Any]) -> bool:
    value = _get(record, "success")
    if value is True:
        return True
    status = _get(record, "status", _get(record, "outcome"))
    return isinstance(status, str) and status.strip().lower() in {
        "success", "successful", "passed", "succeeded",
    }


def materialize_sft(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[MaterializedSample, ...]:
    """Materialize successful trajectories with an explicit human correction."""
    output: list[MaterializedSample] = []
    for record in _records(records):
        if not _successful(record):
            raise MaterializationError("SFT source must be a successful trajectory")
        instruction = _text(record, "instruction", required=False) or _text(record, "prompt")
        correction = _get(record, "human_correction", _get(record, "correction"))
        if isinstance(correction, Mapping):
            response = correction.get("response", correction.get("text"))
            correction_id = correction.get("correction_id", correction.get("id"))
        else:
            response = correction
            correction_id = None
        if not isinstance(response, str) or not response.strip():
            raise MaterializationError("SFT source requires a human correction")
        payload = {
            "instruction": instruction,
            "response": response.strip(),
        }
        trajectory_id = _get(record, "trajectory_id")
        if trajectory_id:
            payload["trajectory_id"] = trajectory_id
        if correction_id:
            payload["correction_id"] = str(correction_id)
        output.append(_sample(
            "sft", payload, record, source_kind="successful_trajectory",
            extra_metadata={"trajectory_id": trajectory_id,
                            "correction_id": correction_id}))
    return tuple(output)


def materialize_preference(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[MaterializedSample, ...]:
    """Materialize preference pairs from the six frozen source categories."""
    output: list[MaterializedSample] = []
    for record in _records(records):
        chosen = _text(record, "chosen")
        rejected = _text(record, "rejected")
        source = _text(record, "preference_source")
        if source not in PREFERENCE_SOURCES:
            raise MaterializationError(f"unsupported preference source: {source!r}")
        payload: dict[str, Any] = {
            "prompt": _text(record, "prompt"),
            "chosen": chosen,
            "rejected": rejected,
            "preference_source": source,
        }
        for key in ("chosen_id", "rejected_id", "rationale"):
            value = _get(record, key)
            if value is not None:
                payload[key] = value
        output.append(_sample(
            "preference", payload, record, source_kind=source,
            extra_metadata={"preference_source": source}))
    return tuple(output)


def materialize_distillation(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[MaterializedSample, ...]:
    """Materialize annotations produced by a declared strong teacher model."""
    output: list[MaterializedSample] = []
    for record in _records(records):
        if _get(record, "teacher_is_strong") is False:
            raise MaterializationError("distillation source teacher is not strong")
        strength = _get(record, "teacher_strength")
        if strength is not None and str(strength).lower() not in {"strong", "frontier"}:
            raise MaterializationError("distillation source teacher is not strong")
        payload: dict[str, Any] = {
            "input": _text(record, "input"),
            "teacher_output": _text(record, "teacher_output"),
            "teacher_model": _text(record, "teacher_model"),
        }
        for key in ("teacher_reasoning", "verification", "task_type"):
            value = _get(record, key)
            if value is not None:
                payload[key] = value
        output.append(_sample(
            "distillation", payload, record, source_kind="strong_teacher",
            extra_metadata={"teacher_model": payload["teacher_model"]}))
    return tuple(output)


def materialize_regression(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[MaterializedSample, ...]:
    """Materialize the 3B hard-example stream as regression samples."""
    output: list[MaterializedSample] = []
    for record in _records(records):
        source = _get(record, "regression_source")
        dataset_key = _get(record, "dataset_key")
        if source != "hard_example" and dataset_key != "hard_examples":
            raise MaterializationError(
                "regression source must be a 3B hard_example")
        evidence = _get(record, "failure_evidence")
        if not isinstance(evidence, Mapping) or not evidence:
            raise MaterializationError("hard_example requires failure_evidence")
        payload: dict[str, Any] = {
            "input": _get(record, "input"),
            "expected": _get(record, "expected"),
            "regression_source": "hard_example",
            "failure_evidence": evidence,
        }
        for key in ("eval_case_id", "baseline_version", "trajectory_id"):
            value = _get(record, key)
            if value is not None:
                payload[key] = value
        if not isinstance(payload["input"], str) or not payload["input"].strip():
            raise MaterializationError("hard_example input is required")
        if not isinstance(payload["expected"], str) or not payload["expected"].strip():
            raise MaterializationError("hard_example expected is required")
        output.append(_sample(
            "regression", payload, record, source_kind="hard_example",
            extra_metadata={"eval_case_id": payload.get("eval_case_id")}))
    return tuple(output)


class DatasetMaterializer:
    """Namespaced facade for callers that prefer one materializer object."""

    sft = staticmethod(materialize_sft)
    preference = staticmethod(materialize_preference)
    distillation = staticmethod(materialize_distillation)
    regression = staticmethod(materialize_regression)


# Explicit aliases make source-oriented call sites read naturally.
materialize_sft_samples = materialize_sft
materialize_preference_samples = materialize_preference
materialize_distillation_samples = materialize_distillation
materialize_regression_samples = materialize_regression
