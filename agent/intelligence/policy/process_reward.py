"""Deterministic step-level Process Reward materialization (3F2-1).

This module is an offline labeling boundary.  It consumes an already captured
trajectory, calls an injected Process Reward provider when available, and
emits immutable step signals that can be attached to the 3F1 tool-use or
planning dataset shapes.  It does not serve a model, mutate a trajectory, or
invoke the 3E6 training pipeline.

The provider call deliberately follows ``agent.engine.reward.contracts``:
``provider(step_id, step) -> ProcessRewardSignal``.  A rule fallback is never
implicit; callers must opt in and the resulting lineage records that rules,
rather than the reward model, produced the labels.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from agent.engine.reward.contracts import ProcessRewardSignal


class ProcessRewardError(ValueError):
    """A trajectory or reward signal is not safe to materialize."""


class RewardModelUnavailable(ProcessRewardError):
    """The injected reward model cannot score this trajectory."""


ENVS = frozenset({"sim", "prod"})
REWARD_MODEL_SOURCE = "reward_model"
RULE_SOURCE = "rules"
RULE_VERSION = "rules-v1"


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProcessRewardError(f"{name} is required")
    return value.strip()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProcessRewardError(f"{name} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ProcessRewardError(f"{name} must be finite")
    return result


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProcessRewardError(f"{name} must be an object")
    return value


def _step_evidence(step: Mapping[str, Any], trajectory: Mapping[str, Any]) -> Any:
    """Return explicit per-step evidence, rejecting an ungrounded label."""
    for key in ("evidence", "result", "observation", "output", "error", "feedback"):
        if key in step and step[key] is not None:
            value = step[key]
            if isinstance(value, str) and not value.strip():
                continue
            if isinstance(value, Mapping) and not value:
                continue
            return value
    # A trajectory-level evidence object may be used only when it explicitly
    # names the step.  Applying one global outcome to every step would create
    # labels without step-level grounding.
    evidence = trajectory.get("evidence")
    if isinstance(evidence, Mapping):
        step_id = step.get("step_id", step.get("id"))
        if step_id in evidence:
            value = evidence[step_id]
            if value is not None and not (isinstance(value, str) and not value.strip()):
                return value
    raise ProcessRewardError("each trajectory step requires evidence")


def _step_id(step: Mapping[str, Any], index: int) -> str:
    value = step.get("step_id", step.get("id"))
    if value is None or (isinstance(value, str) and not value.strip()):
        return f"step-{index + 1}"
    return _required_text(value, f"step[{index}].step_id")


def _step_kind(step: Mapping[str, Any]) -> str:
    value = step.get("step_kind", step.get("kind", "action"))
    return _required_text(value, "step_kind")


def _status_reward(step: Mapping[str, Any]) -> float:
    """Small deterministic baseline scorer for grounded trajectory evidence."""
    success = step.get("success")
    if success is True:
        return 1.0
    if success is False:
        return -1.0
    status = step.get("status")
    if isinstance(status, str):
        normalized = status.strip().lower()
        if normalized in {"success", "successful", "passed", "succeeded", "completed", "ok"}:
            return 1.0
        if normalized in {"failed", "failure", "error", "cancelled", "rejected"}:
            return -1.0
    if step.get("error") is not None:
        return -1.0
    # Presence of grounded evidence without an explicit failure is a neutral
    # label.  This avoids treating an arbitrary tool result as success.
    return 0.0


def _signal_from_provider(value: Any, *, step_id: str) -> ProcessRewardSignal:
    if isinstance(value, ProcessRewardSignal):
        signal = value
    elif isinstance(value, Mapping):
        try:
            signal = ProcessRewardSignal(
                step_id=value.get("step_id", step_id),
                step_kind=value.get("step_kind", "action"),
                value=value["value"],
                rationale=str(value.get("rationale", "")),
                spec_key=value["spec_key"],
                reward_version=value["reward_version"],
            )
        except Exception as exc:
            raise ProcessRewardError("reward model returned malformed signal") from exc
    else:
        raise ProcessRewardError("reward model must return ProcessRewardSignal")
    if signal.step_id != step_id:
        raise ProcessRewardError(
            f"reward model signal step_id mismatch: expected {step_id!r}, "
            f"got {signal.step_id!r}")
    _finite(signal.value, "reward model value")
    return signal


@dataclass(frozen=True)
class ProcessRewardStep:
    """One validated, evidence-backed step reward label."""

    step_id: str
    action_label: str
    step_kind: str
    reward: float
    rationale: str
    source: str
    source_version: str
    spec_key: str
    reward_version: int
    evidence: Any

    def __post_init__(self) -> None:
        _required_text(self.step_id, "step_id")
        _required_text(self.action_label, "action_label")
        _required_text(self.step_kind, "step_kind")
        _required_text(self.source, "source")
        _required_text(self.source_version, "source_version")
        _required_text(self.spec_key, "spec_key")
        _finite(self.reward, "reward")
        if isinstance(self.reward_version, bool) or not isinstance(self.reward_version, int):
            raise ProcessRewardError("reward_version must be an integer")
        if self.reward_version < 1:
            raise ProcessRewardError("reward_version must be >= 1")
        if self.evidence is None:
            raise ProcessRewardError("evidence is required")
        if isinstance(self.evidence, str) and not self.evidence.strip():
            raise ProcessRewardError("evidence is required")
        if isinstance(self.evidence, Mapping) and not self.evidence:
            raise ProcessRewardError("evidence is required")

    @property
    def signal(self) -> ProcessRewardSignal:
        return ProcessRewardSignal(
            step_id=self.step_id,
            step_kind=self.step_kind,
            value=self.reward,
            rationale=self.rationale,
            spec_key=self.spec_key,
            reward_version=self.reward_version,
        )

    def as_training_signal(self, *, trajectory_id: str, tenant_id: str, env: str) -> dict[str, Any]:
        return {
            "trajectory_id": trajectory_id,
            "tenant_id": tenant_id,
            "env": env,
            "step_id": self.step_id,
            "action_label": self.action_label,
            "reward": self.reward,
            "source": self.source,
            "source_version": self.source_version,
            "spec_key": self.spec_key,
            "reward_version": self.reward_version,
            "rationale": self.rationale,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class ProcessRewardResult:
    """Complete deterministic process-reward annotation for one trajectory."""

    trajectory_id: str
    tenant_id: str
    env: str
    steps: tuple[ProcessRewardStep, ...]
    total_reward: float
    source: str
    source_version: str
    lineage: Mapping[str, Any]
    evidence: Mapping[str, Any]
    result_id: str

    def __post_init__(self) -> None:
        if not self.steps:
            raise ProcessRewardError("at least one process reward step is required")
        _finite(self.total_reward, "total_reward")
        reconstructed = sum(step.reward for step in self.steps)
        if not math.isclose(self.total_reward, reconstructed, rel_tol=0.0, abs_tol=1e-12):
            raise ProcessRewardError("total_reward does not equal sum of step rewards")
        if not isinstance(self.lineage, Mapping) or not self.lineage:
            raise ProcessRewardError("lineage evidence is required")
        if not isinstance(self.evidence, Mapping) or not self.evidence:
            raise ProcessRewardError("process reward evidence is required")

    @property
    def training_signals(self) -> tuple[dict[str, Any], ...]:
        return tuple(step.as_training_signal(
            trajectory_id=self.trajectory_id, tenant_id=self.tenant_id, env=self.env)
            for step in self.steps)

    @property
    def step_rewards(self) -> tuple[ProcessRewardStep, ...]:
        """Explicit alias used by policy trainers consuming step labels."""
        return self.steps

    def reconstruct_total(self) -> float:
        """Recompute the scalar from step labels for consistency checks."""
        return sum(step.reward for step in self.steps)

    def to_dataset_record(self, *, dataset_type: str = "tool_use",
                          trajectory: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Attach labels to a 3F1-compatible tool-use or planning record."""
        if dataset_type not in {"tool_use", "planning"}:
            raise ProcessRewardError(f"unsupported policy dataset type: {dataset_type!r}")
        source = dict(trajectory or {})
        raw_steps = source.get("steps")
        if not isinstance(raw_steps, Sequence) or isinstance(raw_steps, (str, bytes)):
            raw_steps = [{} for _ in self.steps]
        if len(raw_steps) != len(self.steps):
            raise ProcessRewardError("trajectory steps do not match reward labels")
        labeled_steps: list[dict[str, Any]] = []
        for raw, label in zip(raw_steps, self.steps):
            if not isinstance(raw, Mapping):
                raise ProcessRewardError("trajectory steps must be objects")
            labeled = dict(raw)
            labeled["action_label"] = label.action_label
            labeled["reward"] = label.reward
            labeled["step_id"] = label.step_id
            labeled_steps.append(labeled)
        result = dict(source)
        result.update({
            "tenant_id": self.tenant_id, "env": self.env,
            "trajectory_id": self.trajectory_id, "steps": labeled_steps,
            "process_reward_source": self.source,
            "process_reward_source_version": self.source_version,
        })
        if dataset_type == "planning":
            result.setdefault("goal", result.get("instruction", ""))
            result.setdefault("outcome", "completed")
        return result


def _rule_step_signal(
    step: Mapping[str, Any], *, step_id: str, spec_key: str,
    reward_version: int, rule_scorer: Callable[[Mapping[str, Any]], Any] | None,
) -> ProcessRewardSignal:
    scorer = rule_scorer or _status_reward
    try:
        value = _finite(scorer(step), "rule reward")
    except ProcessRewardError:
        raise
    except Exception as exc:
        raise ProcessRewardError("rule reward scorer failed") from exc
    return ProcessRewardSignal(
        step_id=step_id, step_kind=_step_kind(step), value=value,
        rationale="deterministic rule fallback", spec_key=spec_key,
        reward_version=reward_version)


async def materialize_process_reward(
    trajectory: Mapping[str, Any], *,
    reward_model: Any = None,
    allow_rule_fallback: bool = False,
    rule_scorer: Callable[[Mapping[str, Any]], Any] | None = None,
    spec_key: str = "process_reward",
    reward_version: int = 1,
    source_version: str | None = None,
) -> ProcessRewardResult:
    """Annotate every step of a trajectory with a validated reward signal.

    ``reward_model`` must be an async callable compatible with
    ``ProcessRewardProvider``.  ``None`` or an explicit
    :class:`RewardModelUnavailable` may use rules only when
    ``allow_rule_fallback=True``; malformed model output is never swallowed.
    """
    if not isinstance(trajectory, Mapping):
        raise ProcessRewardError("trajectory must be an object")
    tenant_id = _required_text(trajectory.get("tenant_id"), "tenant_id")
    env = _required_text(trajectory.get("env"), "env")
    if env not in ENVS:
        raise ProcessRewardError(f"unsupported env: {env!r}")
    trajectory_id = _required_text(
        trajectory.get("trajectory_id", trajectory.get("id")), "trajectory_id")
    spec_key = _required_text(spec_key, "spec_key")
    if isinstance(reward_version, bool) or not isinstance(reward_version, int) or reward_version < 1:
        raise ProcessRewardError("reward_version must be a positive integer")
    steps_value = trajectory.get("steps")
    if not isinstance(steps_value, Sequence) or isinstance(steps_value, (str, bytes)) or not steps_value:
        raise ProcessRewardError("trajectory requires a non-empty steps list")
    steps = list(steps_value)
    normalized: list[tuple[str, Mapping[str, Any], Any]] = []
    seen_ids: set[str] = set()
    for index, value in enumerate(steps):
        step = _mapping(value, f"step[{index}]")
        action_label = _required_text(
            step.get("action_label", step.get("action")),
            f"step[{index}].action_label")
        step_id = _step_id(step, index)
        if step_id in seen_ids:
            raise ProcessRewardError(f"duplicate step_id: {step_id!r}")
        seen_ids.add(step_id)
        step_tenant = step.get("tenant_id")
        if step_tenant is not None and step_tenant != tenant_id:
            raise ProcessRewardError(f"step {step_id!r} belongs to another tenant")
        step_env = step.get("env")
        if step_env is not None and step_env != env:
            raise ProcessRewardError(f"step {step_id!r} belongs to another env")
        evidence = _step_evidence(step, trajectory)
        normalized.append((step_id, {**dict(step), "action_label": action_label}, evidence))

    using_rules = reward_model is None
    if using_rules and not allow_rule_fallback:
        raise RewardModelUnavailable(
            "reward model is unavailable; set allow_rule_fallback=True explicitly")
    labels: list[ProcessRewardStep] = []
    resolved_spec_key: str | None = None
    resolved_version: int | None = None
    resolved_source_version = source_version or RULE_VERSION
    fallback_triggered = False
    for step_id, step, evidence in normalized:
        if using_rules:
            signal = _rule_step_signal(
                step, step_id=step_id, spec_key=spec_key,
                reward_version=reward_version, rule_scorer=rule_scorer)
        else:
            try:
                value = reward_model(step_id, dict(step))
                if inspect.isawaitable(value):
                    value = await value
            except (RewardModelUnavailable, TimeoutError, ConnectionError) as exc:
                if not allow_rule_fallback:
                    raise RewardModelUnavailable("reward model unavailable") from exc
                using_rules = True
                fallback_triggered = True
                break
            else:
                signal = _signal_from_provider(value, step_id=step_id)
        if signal.step_id != step_id:
            raise ProcessRewardError("process reward step identity mismatch")
        if not using_rules and resolved_spec_key is not None and signal.spec_key != resolved_spec_key:
            raise ProcessRewardError("reward model spec_key differs across trajectory")
        if not using_rules and resolved_version is not None and signal.reward_version != resolved_version:
            raise ProcessRewardError("reward model reward_version differs across trajectory")
        if signal.spec_key != spec_key and using_rules:
            raise ProcessRewardError("rule reward spec_key mismatch")
        resolved_spec_key = signal.spec_key
        resolved_version = signal.reward_version
        if not using_rules and source_version is None:
            resolved_source_version = f"{signal.spec_key}-v{signal.reward_version}"
        labels.append(ProcessRewardStep(
            step_id=step_id, action_label=step["action_label"],
            step_kind=signal.step_kind, reward=_finite(signal.value, "reward"),
            rationale=signal.rationale, source=RULE_SOURCE if using_rules else REWARD_MODEL_SOURCE,
            source_version=resolved_source_version, spec_key=signal.spec_key,
            reward_version=signal.reward_version, evidence=evidence))

    if fallback_triggered:
        # Do not mix partially model-scored and rule-scored labels.  Restart
        # the batch in explicit fallback mode so every emitted label has a
        # truthful source/version in its lineage.
        labels = []
        resolved_spec_key = spec_key
        resolved_version = reward_version
        resolved_source_version = source_version or RULE_VERSION
        for step_id, step, evidence in normalized:
            signal = _rule_step_signal(
                step, step_id=step_id, spec_key=spec_key,
                reward_version=reward_version, rule_scorer=rule_scorer)
            labels.append(ProcessRewardStep(
                step_id=step_id, action_label=step["action_label"],
                step_kind=signal.step_kind, reward=_finite(signal.value, "reward"),
                rationale=signal.rationale, source=RULE_SOURCE,
                source_version=resolved_source_version, spec_key=signal.spec_key,
                reward_version=signal.reward_version, evidence=evidence))

    source = RULE_SOURCE if all(item.source == RULE_SOURCE for item in labels) else REWARD_MODEL_SOURCE
    if any(item.source != source for item in labels):
        source = "mixed"
    result_evidence = {
        "trajectory_id": trajectory_id,
        "step_count": len(labels),
        "steps": {
            item.step_id: {
                "evidence": item.evidence,
                "evidence_hash": _digest(item.evidence),
                "source": item.source,
                "source_version": item.source_version,
            }
            for item in labels
        },
    }
    lineage = {
        "materializer": "process_reward",
        "trajectory_id": trajectory_id,
        "tenant_id": tenant_id,
        "env": env,
        "source": source,
        "source_version": resolved_source_version,
        "spec_key": resolved_spec_key,
        "reward_version": resolved_version,
        "step_ids": [item.step_id for item in labels],
    }
    identity = {"lineage": lineage, "labels": [
        {"step_id": item.step_id, "reward": item.reward,
         "evidence": item.evidence} for item in labels]}
    lineage = {**lineage, "content_hash": _digest(identity)}
    return ProcessRewardResult(
        trajectory_id=trajectory_id, tenant_id=tenant_id, env=env,
        steps=tuple(labels), total_reward=sum(item.reward for item in labels),
        source=source, source_version=resolved_source_version,
        lineage=lineage, evidence=result_evidence,
        result_id=f"process-reward-{_digest(identity)}")


# Noun/verb aliases keep the boundary easy to consume without introducing a
# second implementation or a second result shape.
annotate_trajectory = materialize_process_reward
score_trajectory = materialize_process_reward
annotate_process_reward = materialize_process_reward


__all__ = [
    "ProcessRewardError", "ProcessRewardResult", "ProcessRewardStep",
    "REWARD_MODEL_SOURCE", "RULE_SOURCE", "RULE_VERSION",
    "RewardModelUnavailable", "materialize_process_reward",
    "annotate_trajectory", "annotate_process_reward", "score_trajectory",
]
