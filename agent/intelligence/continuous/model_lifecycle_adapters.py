"""Local completed-run -> Registry admission -> shadow stage adapters.

The adapter closes the 3E/3G local lifecycle without pretending to be a
trainer, evaluator, Registry, or Gateway.  Every external state transition is
an injected authority receipt.  Only an externally succeeded TrainingRun may
advance, and the final shadow receipt must explicitly remain non-serving.
The same boundary supports distilled and reward models.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Mapping

from agent.intelligence.continuous.training import TriggerEvent


class LocalModelLifecycleError(ValueError):
    """A lifecycle authority or receipt violated the local fail-closed contract."""


_KINDS = frozenset({"distilled", "reward"})
_SENSITIVE = (
    "secret", "token", "password", "credential", "authorization",
    "api_key", "access_key", "private_key",
)
_HEX = frozenset("0123456789abcdef")


def _identity(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise LocalModelLifecycleError(f"{name} is invalid")
    lowered = value.lower().replace("-", "_")
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise LocalModelLifecycleError(f"{name} is invalid")
    return value


def _digest(value: Any, name: str) -> str:
    if (not isinstance(value, str) or len(value) != 64 or
            any(char not in _HEX for char in value)):
        raise LocalModelLifecycleError(f"{name} is invalid")
    return value


def _exact(value: Any, keys: set[str]) -> Mapping[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise LocalModelLifecycleError("lifecycle receipt is invalid")
    return value


async def _invoke(authority: Any, method: str, **kwargs: Any) -> Any:
    target = getattr(authority, method, None)
    if not callable(target):
        raise LocalModelLifecycleError("lifecycle authority is missing")
    try:
        value = target(**kwargs)
        if inspect.isawaitable(value):
            value = await value
        return value
    except LocalModelLifecycleError:
        raise
    except Exception:
        raise LocalModelLifecycleError("lifecycle authority failed") from None


@dataclass(frozen=True)
class CompletedTrainingRunReceipt:
    run_id: str
    job_id: str
    tenant_id: str
    env: str
    task_version: int
    model_kind: str
    model_version_id: str
    artifact_id: str
    artifact_sha256: str
    lineage_sha256: str
    status: str = "succeeded"

    def __post_init__(self) -> None:
        for name in ("run_id", "job_id", "tenant_id", "model_version_id", "artifact_id"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        if (self.env != "sim" or isinstance(self.task_version, bool) or
                not isinstance(self.task_version, int) or self.task_version < 1 or
                self.model_kind not in _KINDS or self.status != "succeeded"):
            raise LocalModelLifecycleError("completed training receipt is invalid")
        object.__setattr__(self, "artifact_sha256", _digest(
            self.artifact_sha256, "artifact_sha256"))
        object.__setattr__(self, "lineage_sha256", _digest(
            self.lineage_sha256, "lineage_sha256"))


class LocalModelLifecycleAdapters:
    """Provide the ``model_eval`` and ``shadow`` stages for one model kind."""

    def __init__(self, *, model_kind: str, completion_authority: Any,
                 registry_authority: Any, shadow_authority: Any,
                 lineage_authority: Any) -> None:
        if model_kind not in _KINDS:
            raise LocalModelLifecycleError("model kind is invalid")
        for authority, method in (
            (completion_authority, "read"), (registry_authority, "admit"),
            (shadow_authority, "submit"), (lineage_authority, "record"),
        ):
            if not callable(getattr(authority, method, None)):
                raise LocalModelLifecycleError("lifecycle authority is missing")
        self.model_kind = model_kind
        self._completion = completion_authority
        self._registry = registry_authority
        self._shadow = shadow_authority
        self._lineage = lineage_authority

    @staticmethod
    def _scope(event: Any) -> TriggerEvent:
        if type(event) is not TriggerEvent or event.env != "sim":
            raise LocalModelLifecycleError("local lifecycle requires a sim TriggerEvent")
        return event

    @staticmethod
    def _training_binding(context: Any, event: TriggerEvent) -> tuple[str, str]:
        if not isinstance(context, Mapping):
            raise LocalModelLifecycleError("training context is required")
        training = context.get("training")
        if not isinstance(training, Mapping) or training.get("passed") is not True:
            raise LocalModelLifecycleError("completed training stage is required")
        job_id = _identity(training.get("job_id"), "job_id")
        run_id = _identity(training.get("run_id"), "run_id")
        view = training.get("view")
        if not isinstance(view, Mapping):
            raise LocalModelLifecycleError("training receipt view is invalid")
        run_view = view.get("run")
        if (not isinstance(run_view, Mapping) or run_view.get("run_id") != run_id or
                run_view.get("job_id") != job_id or
                (run_view.get("tenant_id"), run_view.get("env")) != (
                    event.tenant_id, event.env) or run_view.get("status") != "queued"):
            raise LocalModelLifecycleError("training receipt scope is invalid")
        return job_id, run_id

    async def model_eval(self, *, event: TriggerEvent, context: Mapping[str, Any],
                         stage: str = "model_eval", **_kwargs: Any) -> dict[str, Any]:
        event = self._scope(event)
        if stage != "model_eval":
            raise LocalModelLifecycleError("model evaluation stage is invalid")
        job_id, run_id = self._training_binding(context, event)
        completion = await _invoke(
            self._completion, "read", run_id=run_id,
            tenant_id=event.tenant_id, env=event.env)
        if type(completion) is not CompletedTrainingRunReceipt:
            raise LocalModelLifecycleError("completed training receipt is invalid")
        if (completion.run_id, completion.job_id, completion.tenant_id,
                completion.env, completion.task_version, completion.model_kind) != (
                run_id, job_id, event.tenant_id, event.env,
                event.task_version, self.model_kind):
            raise LocalModelLifecycleError("completed training receipt scope is invalid")
        admission = _exact(await _invoke(
            self._registry, "admit", completion=completion, event=event), {
                "run_id", "tenant_id", "env", "model_version_id", "artifact_id",
                "status", "is_routable", "admission_sha256",
            })
        if ((admission["run_id"], admission["tenant_id"], admission["env"],
             admission["model_version_id"], admission["artifact_id"]) != (
                run_id, event.tenant_id, event.env, completion.model_version_id,
                completion.artifact_id) or admission["status"] != "evaluated" or
                admission["is_routable"] is not True):
            raise LocalModelLifecycleError("Registry admission receipt is invalid")
        admission_digest = _digest(admission["admission_sha256"], "admission_sha256")
        return {
            "passed": True, "model_kind": self.model_kind,
            "tenant_id": event.tenant_id, "env": event.env,
            "job_id": job_id, "run_id": run_id,
            "model_version_id": completion.model_version_id,
            "artifact_id": completion.artifact_id,
            "artifact_sha256": completion.artifact_sha256,
            "completion_lineage_sha256": completion.lineage_sha256,
            "admission_sha256": admission_digest,
        }

    async def shadow(self, *, event: TriggerEvent, context: Mapping[str, Any],
                     stage: str = "shadow", **_kwargs: Any) -> dict[str, Any]:
        event = self._scope(event)
        if stage != "shadow" or not isinstance(context, Mapping):
            raise LocalModelLifecycleError("shadow stage is invalid")
        evaluation = _exact(context.get("model_eval"), {
            "passed", "model_kind", "tenant_id", "env", "job_id", "run_id",
            "model_version_id", "artifact_id", "artifact_sha256",
            "completion_lineage_sha256", "admission_sha256",
        })
        if (evaluation["passed"] is not True or
                (evaluation["tenant_id"], evaluation["env"], evaluation["model_kind"]) != (
                    event.tenant_id, event.env, self.model_kind)):
            raise LocalModelLifecycleError("model evaluation receipt scope is invalid")
        shadow = _exact(await _invoke(
            self._shadow, "submit", evaluation=dict(evaluation), event=event), {
                "tenant_id", "env", "model_version_id", "experiment_id",
                "status", "serving_enabled", "observation_sha256",
            })
        model_version_id = _identity(evaluation["model_version_id"], "model_version_id")
        experiment_id = _identity(shadow["experiment_id"], "experiment_id")
        if ((shadow["tenant_id"], shadow["env"], shadow["model_version_id"]) != (
                event.tenant_id, event.env, model_version_id) or
                shadow["status"] != "completed" or
                shadow["serving_enabled"] is not False):
            raise LocalModelLifecycleError("shadow receipt is invalid")
        observation = _digest(shadow["observation_sha256"], "observation_sha256")
        lineage = _exact(await _invoke(
            self._lineage, "record", event=event, evaluation=dict(evaluation),
            shadow=dict(shadow)), {
                "tenant_id", "env", "run_id", "model_version_id", "experiment_id",
                "lineage_sha256", "recorded",
            })
        if ((lineage["tenant_id"], lineage["env"], lineage["run_id"],
             lineage["model_version_id"], lineage["experiment_id"]) != (
                event.tenant_id, event.env, evaluation["run_id"],
                model_version_id, experiment_id) or lineage["recorded"] is not True):
            raise LocalModelLifecycleError("lineage receipt is invalid")
        lineage_digest = _digest(lineage["lineage_sha256"], "lineage_sha256")
        return {
            "passed": True, "model_kind": self.model_kind,
            "tenant_id": event.tenant_id, "env": event.env,
            "run_id": evaluation["run_id"], "model_version_id": model_version_id,
            "experiment_id": experiment_id, "status": "completed_shadow",
            "serving_enabled": False, "observation_sha256": observation,
            "lineage_sha256": lineage_digest,
        }

    def as_stage_adapters(self) -> dict[str, Any]:
        return {"model_eval": self.model_eval, "shadow": self.shadow}


__all__ = [
    "CompletedTrainingRunReceipt", "LocalModelLifecycleAdapters",
    "LocalModelLifecycleError",
]
