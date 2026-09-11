"""Deterministic SFT/Preference training orchestration (3E4-2).

This module owns metadata and reproducibility checks only.  A trainer is an
injected adapter (``submit(request)`` or a callable); this service never
creates a network client, starts a process, or touches a GPU.  The optional
SQLAlchemy session persists the resulting fields to the existing
``TrainingRun`` ORM without changing its schema.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass, field
from numbers import Real
from typing import Any, Mapping

from agent.domain.training_models import TrainingRequest, TrainingRun


class ReproducibilityError(ValueError):
    """Training metadata, scope or reproducibility contract is invalid."""


def _required_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReproducibilityError(f"{field_name} is required")
    return value.strip()


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    tenant = _required_text(tenant_id, "tenant_id")
    environment = _required_text(env, "env")
    if environment not in {"sim", "prod"}:
        raise ReproducibilityError(f"unsupported env: {environment!r}")
    return tenant, environment


def _jsonable(value: Any, field_name: str) -> Any:
    """Return a canonical JSON-compatible copy, rejecting unstable values."""
    if isinstance(value, Mapping):
        return {
            str(key): _jsonable(value[key], f"{field_name}.{key}")
            for key in sorted(value, key=lambda item: str(item))
        }
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, field_name) for item in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ReproducibilityError(f"{field_name} contains a non-finite number")
        return value
    raise ReproducibilityError(
        f"{field_name} contains unsupported value {type(value).__name__}")


def _canonical_json(value: Any, field_name: str = "value") -> str:
    try:
        return json.dumps(_jsonable(value, field_name), ensure_ascii=False,
                          sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ReproducibilityError(f"{field_name} is not serializable") from exc


@dataclass(frozen=True)
class TrainingSpec:
    """Immutable inputs that define one reproducible training request.

    ``dataset_version_id`` is accepted as an alias for ``dataset_version``
    because the persistence model uses the former name.  Exactly one value is
    required; the normalized property is included in the fingerprint.
    """

    tenant_id: str
    env: str
    kind: str
    base_model: str
    dataset_version: str | None = None
    training_config: Mapping[str, Any] = field(default_factory=dict)
    seed: int = 0
    code_version: str = ""
    training_config_id: str = ""
    dataset_version_id: str | None = None

    def __post_init__(self) -> None:
        tenant, environment = _scope(self.tenant_id, self.env)
        object.__setattr__(self, "tenant_id", tenant)
        object.__setattr__(self, "env", environment)
        kind = _required_text(self.kind, "kind").lower()
        if kind not in {"sft", "preference"}:
            raise ReproducibilityError(
                "kind must be one of 'sft' or 'preference'")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "base_model",
                           _required_text(self.base_model, "base_model"))
        dataset = self.dataset_version or self.dataset_version_id
        dataset = _required_text(dataset, "dataset_version")
        if self.dataset_version and self.dataset_version_id and \
                self.dataset_version != self.dataset_version_id:
            raise ReproducibilityError(
                "dataset_version and dataset_version_id disagree")
        object.__setattr__(self, "dataset_version", dataset)
        object.__setattr__(self, "dataset_version_id", dataset)
        if not isinstance(self.training_config, Mapping):
            raise ReproducibilityError("training_config must be a mapping")
        # Validate and freeze the JSON shape now so later caller mutation
        # cannot silently change a request's fingerprint.
        config = _jsonable(self.training_config, "training_config")
        object.__setattr__(self, "training_config", config)
        if not isinstance(self.seed, int) or isinstance(self.seed, bool) or self.seed < 0:
            raise ReproducibilityError("seed must be a non-negative integer")
        object.__setattr__(self, "code_version",
                           _required_text(self.code_version, "code_version"))
        if self.training_config_id:
            object.__setattr__(self, "training_config_id",
                               _required_text(self.training_config_id,
                                              "training_config_id"))

    @property
    def fingerprint_payload(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "env": self.env,
            "kind": self.kind,
            "base_model": self.base_model,
            "dataset_version": self.dataset_version,
            "training_config": self.training_config,
            "seed": self.seed,
            "code_version": self.code_version,
        }

    @property
    def fingerprint(self) -> str:
        return spec_fingerprint(self)

    def request(self) -> TrainingRequest:
        """Build the existing safe TrainerAdapter request contract."""
        return TrainingRequest(
            tenant_id=self.tenant_id, env=self.env,
            base_model=self.base_model,
            dataset_version_id=self.dataset_version,
            config=self.training_config, seed=self.seed,
            code_version=self.code_version)


def spec_fingerprint(spec: TrainingSpec) -> str:
    """Hash the canonical, scope-bound inputs of a training specification."""
    if not isinstance(spec, TrainingSpec):
        raise ReproducibilityError("spec_fingerprint requires TrainingSpec")
    return hashlib.sha256(
        _canonical_json(spec.fingerprint_payload, "training spec").encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class TrainerOutput:
    """Normalized output expected from an injected trainer."""

    checkpoint: str
    metrics: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "checkpoint",
                           _required_text(self.checkpoint, "checkpoint"))
        if not isinstance(self.metrics, Mapping) or not self.metrics:
            raise ReproducibilityError("metrics are required")
        object.__setattr__(self, "metrics",
                           _jsonable(self.metrics, "metrics"))


@dataclass(frozen=True)
class ReproducibleTrainingRun:
    """Auditable run record independent of the optional ORM session."""

    spec: TrainingSpec
    checkpoint: str
    metrics: Mapping[str, Any]
    status: str = "succeeded"
    run_id: str = ""
    orm_run: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        output = TrainerOutput(self.checkpoint, self.metrics)
        object.__setattr__(self, "checkpoint", output.checkpoint)
        object.__setattr__(self, "metrics", output.metrics)
        if self.status not in {"queued", "running", "succeeded", "failed", "cancelled"}:
            raise ReproducibilityError(f"unsupported run status: {self.status!r}")

    @property
    def fingerprint(self) -> str:
        return self.spec.fingerprint

    @property
    def dataset_version(self) -> str:
        return self.spec.dataset_version

    @property
    def seed(self) -> int:
        return self.spec.seed


@dataclass(frozen=True)
class ReproducibilityResult:
    passed: bool
    threshold: float
    max_delta: float
    compared_metrics: tuple[str, ...]
    reason: str = ""


def _threshold(threshold: Any) -> float:
    if not isinstance(threshold, Real) or isinstance(threshold, bool):
        raise ReproducibilityError("metric threshold must be a finite number")
    value = float(threshold)
    if not math.isfinite(value) or value < 0:
        raise ReproducibilityError("metric threshold must be non-negative")
    return value


def _numeric_metrics(metrics: Mapping[str, Any]) -> dict[str, float]:
    return {
        str(name): float(value)
        for name, value in metrics.items()
        if isinstance(value, Real) and not isinstance(value, bool)
        and math.isfinite(float(value))
    }


def compare_metrics(
    reference: Mapping[str, Any], rerun: Mapping[str, Any], *, threshold: float,
) -> ReproducibilityResult:
    """Compare numeric metric deltas against an explicit reproducibility bound."""
    limit = _threshold(threshold)
    if not isinstance(reference, Mapping) or not isinstance(rerun, Mapping):
        raise ReproducibilityError("reference and rerun metrics must be mappings")
    left, right = _numeric_metrics(reference), _numeric_metrics(rerun)
    names = tuple(sorted(set(left) & set(right)))
    if not names:
        raise ReproducibilityError("no common numeric metrics to compare")
    max_delta = max(abs(left[name] - right[name]) for name in names)
    return ReproducibilityResult(
        passed=max_delta <= limit, threshold=limit, max_delta=max_delta,
        compared_metrics=names,
        reason="" if max_delta <= limit else "metric delta exceeds threshold")


def compare_reproducibility(
    reference: ReproducibleTrainingRun,
    rerun: ReproducibleTrainingRun,
    *,
    threshold: float,
) -> ReproducibilityResult:
    """Verify same scope/spec and compare the resulting numeric metrics."""
    if not isinstance(reference, ReproducibleTrainingRun) or \
            not isinstance(rerun, ReproducibleTrainingRun):
        raise ReproducibilityError("reproducibility requires training run records")
    if reference.spec.tenant_id != rerun.spec.tenant_id or \
            reference.spec.env != rerun.spec.env:
        raise ReproducibilityError("training runs must share tenant and env")
    if reference.seed != rerun.seed or \
            reference.dataset_version != rerun.dataset_version:
        raise ReproducibilityError(
            "reproducibility requires the same seed and dataset version")
    if reference.fingerprint != rerun.fingerprint:
        raise ReproducibilityError("training spec fingerprints differ")
    return compare_metrics(reference.metrics, rerun.metrics, threshold=threshold)


reproducibility_test = compare_reproducibility


class TrainingOrchestrator:
    """Run one spec through an injected trainer and optionally persist it."""

    def __init__(self, trainer: Any):
        if trainer is None or not (callable(trainer) or hasattr(trainer, "submit")):
            raise ReproducibilityError("trainer adapter is required")
        self.trainer = trainer

    async def execute(
        self,
        spec: TrainingSpec,
        *,
        session: Any = None,
        training_job_id: str = "",
        training_config_id: str | None = None,
        model_version_id: str | None = None,
    ) -> ReproducibleTrainingRun:
        if not isinstance(spec, TrainingSpec):
            raise ReproducibilityError("execute requires TrainingSpec")
        request = spec.request()
        submit = self.trainer.submit if hasattr(self.trainer, "submit") else self.trainer
        output = submit(request)
        if inspect.isawaitable(output):
            output = await output
        normalized = self._normalize_output(output)
        record = ReproducibleTrainingRun(
            spec=spec, checkpoint=normalized.checkpoint,
            metrics=normalized.metrics)
        if session is not None:
            if not training_job_id.strip():
                raise ReproducibilityError(
                    "training_job_id is required when persisting TrainingRun")
            config_id = training_config_id or spec.training_config_id
            if not config_id or not str(config_id).strip():
                raise ReproducibilityError(
                    "training_config_id is required when persisting TrainingRun")
            orm_run = TrainingRun(
                tenant_id=spec.tenant_id, env=spec.env, version=1,
                training_job_id=training_job_id,
                training_config_id=str(config_id),
                model_version_id=model_version_id,
                base_model=spec.base_model,
                dataset_version_id=spec.dataset_version,
                seed=spec.seed, checkpoint_id=record.checkpoint,
                metrics=dict(record.metrics), status=record.status,
                code_version=spec.code_version,
                lineage={"fingerprint": record.fingerprint,
                         "kind": spec.kind,
                         "training_config": spec.training_config},
            )
            session.add(orm_run)
            await session.flush()
            record = ReproducibleTrainingRun(
                spec=spec, checkpoint=record.checkpoint,
                metrics=record.metrics, status=record.status,
                run_id=orm_run.id, orm_run=orm_run)
        return record

    @staticmethod
    def _normalize_output(output: Any) -> TrainerOutput:
        if isinstance(output, TrainerOutput):
            return output
        if isinstance(output, Mapping):
            checkpoint = output.get("checkpoint") or output.get("checkpoint_id")
            metrics = output.get("metrics")
        else:
            checkpoint = (getattr(output, "checkpoint", None)
                          or getattr(output, "checkpoint_id", None))
            metrics = getattr(output, "metrics", None)
        return TrainerOutput(checkpoint=checkpoint, metrics=metrics)

    run = execute


class ReproducibilityService:
    """Facade for callers that only need fingerprints and comparison tests."""

    fingerprint = staticmethod(spec_fingerprint)
    compare = staticmethod(compare_reproducibility)
    test = staticmethod(compare_reproducibility)


__all__ = [
    "ReproducibilityError", "ReproducibilityResult",
    "ReproducibleTrainingRun", "ReproducibilityService",
    "TrainingOrchestrator", "TrainingSpec", "TrainerOutput",
    "compare_metrics", "compare_reproducibility", "reproducibility_test",
    "spec_fingerprint",
]
