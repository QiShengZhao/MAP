"""Preference Data → Reward Model pipeline (3E6-1).

The pipeline is an orchestration contract, not a trainer or runtime path.  It
accepts preference records, builds a deterministic reward dataset, submits a
``TrainingRequest`` to an injected adapter, validates evaluation evidence, and
returns a versioned reward-model registry entry.  No network, subprocess, GPU,
ORM session, or model-router call is performed here.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from agent.domain.model_registry_models import MODEL_TYPES
from agent.domain.training_models import TrainingRequest


VALID_CONSENTS = frozenset({"own_models", "shared_models"})


class RewardPipelineError(ValueError):
    """Reward Model pipeline contract violation; all failures fail closed."""


@dataclass(frozen=True)
class PreferenceExample:
    pair_id: str
    tenant_id: str
    env: str
    consent_scope: str
    chosen: str
    rejected: str
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class RewardDataset:
    dataset_id: str
    dataset_version_id: str
    tenant_id: str
    env: str
    consent_scope: str
    examples: tuple[PreferenceExample, ...]
    content_hash: str
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class RewardTrainingResult:
    training_id: str
    tenant_id: str
    env: str
    status: str
    model_ref: str
    artifact_uri: str
    content_hash: str
    submission: Any
    lineage: Mapping[str, Any]


@dataclass(frozen=True)
class RewardEvaluation:
    eval_suite_id: str
    benchmark_name: str
    metric_name: str
    passed: bool
    score: float
    threshold: float | None
    evidence: Mapping[str, Any]


@dataclass(frozen=True)
class RewardModelRegistryEntry:
    model_id: str
    model_version_id: str
    model_type: str
    tenant_id: str
    env: str
    version: int
    status: str
    is_routable: bool
    model_ref: str
    artifact_uri: str
    content_hash: str
    lineage: Mapping[str, Any]
    evaluation_evidence: Mapping[str, Any]


@dataclass(frozen=True)
class RewardPipelineResult:
    stage_names: tuple[str, ...]
    dataset: RewardDataset
    training: RewardTrainingResult
    evaluation: RewardEvaluation
    registry: RewardModelRegistryEntry


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RewardPipelineError(f"{name} is required")
    return value.strip()


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    tenant = _required_text(tenant_id, "tenant_id")
    environment = _required_text(env, "env")
    if environment not in {"sim", "prod"}:
        raise RewardPipelineError(f"unsupported env: {environment!r}")
    return tenant, environment


def _pair_field(pair: Any, primary: str, fallback: str, default: Any = None) -> Any:
    value = getattr(pair, primary, None)
    if value is not None:
        return value
    return getattr(pair, fallback, default)


def _normalize_pair(pair: Any, *, tenant_id: str, env: str) -> PreferenceExample:
    pair_id = _required_text(
        getattr(pair, "pair_id", None) or getattr(pair, "id", None), "pair_id")
    pair_tenant = getattr(pair, "tenant_id", None)
    if pair_tenant not in (None, tenant_id):
        raise RewardPipelineError(
            f"preference pair {pair_id!r} belongs to another tenant")
    pair_env = getattr(pair, "env", None)
    if pair_env not in (None, env):
        raise RewardPipelineError(
            f"preference pair {pair_id!r} belongs to another env")
    consent = _required_text(
        getattr(pair, "consent_scope", None), "consent_scope")
    if consent not in VALID_CONSENTS:
        raise RewardPipelineError(
            f"preference pair {pair_id!r} consent is not training-eligible")
    status = getattr(pair, "status", "paired")
    if status != "paired":
        raise RewardPipelineError(
            f"preference pair {pair_id!r} must be paired before RM training")
    chosen = _required_text(
        _pair_field(pair, "chosen", "chosen_decision_id"), "chosen")
    rejected = _required_text(
        _pair_field(pair, "rejected", "rejected_decision_id"), "rejected")
    if chosen == rejected:
        raise RewardPipelineError(
            f"preference pair {pair_id!r} chosen and rejected must differ")
    lineage = dict(getattr(pair, "lineage", None) or {})
    # The persisted PreferencePair contract carries provenance in one of the
    # origin columns rather than a free-form ``lineage`` JSON field.  Preserve
    # the same fail-closed rule while accepting that canonical shape.
    if not lineage:
        for field in ("origin_case_id", "origin_task_id"):
            origin = getattr(pair, field, None)
            if isinstance(origin, str) and origin.strip():
                lineage[field] = origin.strip()
    if not lineage:
        raise RewardPipelineError(
            f"preference pair {pair_id!r} lineage is required")
    lineage.setdefault("preference_pair_id", pair_id)
    return PreferenceExample(
        pair_id=pair_id, tenant_id=tenant_id, env=env,
        consent_scope=consent, chosen=chosen, rejected=rejected,
        lineage=lineage)


def _as_evaluation(value: Any) -> RewardEvaluation:
    if isinstance(value, RewardEvaluation):
        return value
    if not isinstance(value, Mapping):
        raise RewardPipelineError("reward evaluator must return RewardEvaluation")
    try:
        return RewardEvaluation(
            eval_suite_id=str(value["eval_suite_id"]),
            benchmark_name=str(value["benchmark_name"]),
            metric_name=str(value["metric_name"]),
            passed=bool(value["passed"]), score=float(value["score"]),
            threshold=value.get("threshold"), evidence=value.get("evidence") or {},
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RewardPipelineError("malformed reward evaluation result") from exc


class RewardModelPipeline:
    """Run the five RM stages with an injected, side-effect-controlled adapter."""

    STAGES = (
        "preference_data", "reward_dataset", "rm_training",
        "reward_evaluation", "rm_registry")

    def __init__(self, *, trainer_adapter: Any,
                 evaluator: Callable[[RewardDataset, RewardTrainingResult], Any]):
        if trainer_adapter is None or not callable(getattr(trainer_adapter, "submit", None)):
            raise RewardPipelineError("trainer_adapter.submit is required")
        if not callable(evaluator):
            raise RewardPipelineError("reward evaluator is required")
        self.trainer_adapter = trainer_adapter
        self.evaluator = evaluator

    def build_dataset(
        self, *, tenant_id: str, env: str, pairs: Iterable[Any],
        dataset_version_id: str,
    ) -> RewardDataset:
        tenant, environment = _scope(tenant_id, env)
        dataset_version = _required_text(dataset_version_id, "dataset_version_id")
        examples = tuple(
            sorted((_normalize_pair(pair, tenant_id=tenant, env=environment)
                    for pair in pairs), key=lambda item: item.pair_id))
        if not examples:
            raise RewardPipelineError("at least one preference pair is required")
        consent_scopes = {item.consent_scope for item in examples}
        if len(consent_scopes) != 1:
            raise RewardPipelineError("preference pairs must share one consent scope")
        payload = [{
            "pair_id": item.pair_id, "chosen": item.chosen,
            "rejected": item.rejected, "lineage": dict(item.lineage),
        } for item in examples]
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        content_hash = hashlib.sha256(body.encode()).hexdigest()
        dataset_id = f"reward-dataset:{tenant}:{content_hash[:16]}"
        lineage = {
            "source": "preference_pairs",
            "preference_pair_ids": [item.pair_id for item in examples],
            "dataset_version_id": dataset_version,
            "tenant_id": tenant,
            "env": environment,
        }
        return RewardDataset(
            dataset_id=dataset_id, dataset_version_id=dataset_version,
            tenant_id=tenant, env=environment,
            consent_scope=next(iter(consent_scopes)), examples=examples,
            content_hash=content_hash, lineage=lineage)

    def train(
        self, *, dataset: RewardDataset, base_model: str, config: Mapping[str, Any],
        seed: int, code_version: str,
    ) -> RewardTrainingResult:
        request = TrainingRequest(
            tenant_id=dataset.tenant_id, env=dataset.env,
            base_model=_required_text(base_model, "base_model"),
            dataset_version_id=dataset.dataset_version_id, config=config,
            seed=seed, code_version=_required_text(code_version, "code_version"))
        try:
            submission = self.trainer_adapter.submit(request)
        except Exception as exc:  # adapters are an external boundary
            raise RewardPipelineError("RM training adapter failed") from exc
        status = str(getattr(submission, "status", "submitted"))
        if status in {"failed", "cancelled", "error"}:
            raise RewardPipelineError(f"RM training failed with status {status!r}")
        training_id = str(getattr(submission, "training_id", "") or "")
        if not training_id:
            training_id = f"training:{dataset.content_hash[:16]}:{seed}"
        model_ref = str(getattr(submission, "model_ref", "") or
                        f"reward:{base_model}:{training_id}")
        artifact_uri = str(getattr(submission, "artifact_uri", "") or
                           f"pending://{training_id}")
        content_hash = str(getattr(submission, "content_hash", "") or
                           dataset.content_hash)
        lineage = {
            "dataset_id": dataset.dataset_id,
            "dataset_version_id": dataset.dataset_version_id,
            "preference_pair_ids": list(dataset.lineage["preference_pair_ids"]),
            "training_id": training_id,
        }
        return RewardTrainingResult(
            training_id=training_id, tenant_id=dataset.tenant_id,
            env=dataset.env, status=status, model_ref=model_ref,
            artifact_uri=artifact_uri, content_hash=content_hash,
            submission=submission, lineage=lineage)

    def run(
        self, *, tenant_id: str, env: str, pairs: Iterable[Any],
        base_model: str, eval_suite_id: str, dataset_version_id: str,
        config: Mapping[str, Any], seed: int, code_version: str,
        model_version: int = 1,
    ) -> RewardPipelineResult:
        tenant, environment = _scope(tenant_id, env)
        suite_id = _required_text(eval_suite_id, "eval_suite_id")
        if not isinstance(model_version, int) or isinstance(model_version, bool) \
                or model_version < 1:
            raise RewardPipelineError("model_version must be positive")
        dataset = self.build_dataset(
            tenant_id=tenant, env=environment, pairs=pairs,
            dataset_version_id=dataset_version_id)
        training = self.train(
            dataset=dataset, base_model=base_model, config=config,
            seed=seed, code_version=code_version)
        try:
            evaluation = _as_evaluation(self.evaluator(dataset, training))
        except RewardPipelineError:
            raise
        except Exception as exc:
            raise RewardPipelineError("reward evaluation failed") from exc
        if evaluation.eval_suite_id != suite_id:
            raise RewardPipelineError(
                "reward evaluation is bound to another EvalSuite")
        if not evaluation.passed:
            raise RewardPipelineError("reward evaluation failed")
        if evaluation.threshold is None:
            raise RewardPipelineError("reward evaluation threshold is required")
        try:
            score = float(evaluation.score)
            threshold = float(evaluation.threshold)
        except (TypeError, ValueError) as exc:
            raise RewardPipelineError(
                "reward evaluation score and threshold must be numeric") from exc
        if not math.isfinite(score) or not math.isfinite(threshold):
            raise RewardPipelineError(
                "reward evaluation score and threshold must be finite")
        if score < threshold:
            raise RewardPipelineError("reward evaluation is below threshold")
        if not isinstance(evaluation.evidence, Mapping) or not evaluation.evidence:
            raise RewardPipelineError("reward evaluation evidence is required")

        if "reward" not in MODEL_TYPES:
            raise RewardPipelineError("Model Registry does not support reward models")
        model_id = f"reward-model:{tenant}:{base_model}"
        model_version_id = f"{model_id}:v{model_version}"
        lineage = {
            "dataset_id": dataset.dataset_id,
            "dataset_version_id": dataset.dataset_version_id,
            "training_id": training.training_id,
            "preference_pair_ids": list(dataset.lineage["preference_pair_ids"]),
            "eval_suite_id": suite_id,
        }
        registry = RewardModelRegistryEntry(
            model_id=model_id, model_version_id=model_version_id,
            model_type="reward", tenant_id=tenant, env=environment,
            version=model_version, status="evaluated", is_routable=False,
            model_ref=training.model_ref, artifact_uri=training.artifact_uri,
            content_hash=training.content_hash, lineage=lineage,
            evaluation_evidence={
                "benchmark_name": evaluation.benchmark_name,
                "metric_name": evaluation.metric_name,
                "score": evaluation.score,
                "threshold": evaluation.threshold,
                "evidence": dict(evaluation.evidence),
            })
        return RewardPipelineResult(
            stage_names=self.STAGES, dataset=dataset, training=training,
            evaluation=evaluation, registry=registry)


__all__ = [
    "PreferenceExample", "RewardDataset", "RewardEvaluation",
    "RewardModelRegistryEntry", "RewardModelPipeline", "RewardPipelineError",
    "RewardPipelineResult", "RewardTrainingResult", "VALID_CONSENTS",
]
