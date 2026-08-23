"""Deterministic synthetic dataset supply for evaluation (3E2-1).

This module intentionally stops at the dataset boundary.  It does not call a
model or write a dataset: generators produce the existing :class:`RawSample`
shape, with the six synthetic provenance fields in its payload.  A caller can
then pass those samples through ``DatasetFactory`` in ``analysis`` mode.

Synthetic samples are evaluation-only by contract.  A future training path
must make a separate, explicit phase-3 policy decision; silently accepting a
``for_training`` flag here would make it too easy to mix generated and real
data.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

from agent.intelligence.dataset.factory import RawSample
from agent.intelligence.dataset.types import validate_dataset_payload


class SyntheticDataError(ValueError):
    """Base error for invalid synthetic generation requests."""


class UnknownSyntheticType(SyntheticDataError):
    """Raised instead of silently falling back for an unknown generator."""


class SyntheticTrainingError(PermissionError):
    """Synthetic output cannot be admitted to a training purpose."""


class SimulatorContractError(SyntheticDataError):
    """A user/environment simulator adapter returned an invalid result."""


SYNTHETIC_MARKER_FIELDS = (
    "generator_model", "generator_version", "generation_prompt",
    "generation_time", "quality_score",
)
SYNTHETIC_SOURCE = "synthetic"


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _digest(*values: Any) -> str:
    return hashlib.sha256(_canonical(values).encode("utf-8")).hexdigest()


def _timestamp(seed: int, identity: str) -> datetime:
    """Return a stable UTC timestamp for a generation identity.

    Generation time is a provenance field, but using wall-clock time here
    would make a seed no longer deterministic.  The timestamp is therefore a
    stable instant in a documented synthetic epoch.
    """
    seconds = int(identity[:12], 16) % (366 * 24 * 60 * 60)
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(
        seconds=seconds + (int(seed) % 60))


def _require_tenant_env(tenant_id: str, env: str) -> None:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise SyntheticDataError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise SyntheticDataError(f"unsupported env: {env!r}")


def _normalise_request(request: Any) -> Mapping[str, Any]:
    if request is None:
        return {}
    if isinstance(request, Mapping):
        return dict(request)
    if isinstance(request, str) and request.strip():
        return {"request": request.strip()}
    raise SyntheticDataError("generation request must be a mapping or string")


class SimulatorAdapter(Protocol):
    """Adapter contract implemented by a domain user/environment simulator."""

    def simulate(self, *, tenant_id: str, env: str, seed: int,
                 context: Mapping[str, Any]) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class SimulationRequest:
    tenant_id: str
    env: str
    seed: int
    context: Mapping[str, Any]


@dataclass(frozen=True)
class SimulationResult:
    simulator: str
    tenant_id: str
    env: str
    seed: int
    output: Mapping[str, Any]


class _DefaultSimulator:
    def __init__(self, simulator: str) -> None:
        self.simulator = simulator

    def simulate(self, *, tenant_id: str, env: str, seed: int,
                 context: Mapping[str, Any]) -> Mapping[str, Any]:
        rng = random.Random(_digest(self.simulator, tenant_id, env, seed,
                                     context))
        if self.simulator == "user":
            return {
                "role": "user",
                "utterance": str(context.get("request", context.get(
                    "task", "complete the task"))),
                "turn": rng.randint(1, 4),
            }
        return {
            "state": "simulated",
            "event": str(context.get("event", context.get(
                "task", "environment transition"))),
            "step": rng.randint(1, 8),
        }


class _Simulator:
    simulator_name = "simulator"

    def __init__(self, adapter: SimulatorAdapter | Callable[..., Mapping[str, Any]] | None = None):
        self.adapter = adapter

    def simulate(self, *, tenant_id: str, env: str, seed: int = 0,
                 context: Mapping[str, Any] | None = None) -> SimulationResult:
        _require_tenant_env(tenant_id, env)
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise SimulatorContractError("seed must be an integer")
        context = dict(context or {})
        adapter = self.adapter or _DefaultSimulator(self.simulator_name)
        try:
            if hasattr(adapter, "simulate"):
                output = adapter.simulate(tenant_id=tenant_id, env=env,
                                          seed=seed, context=context)
            else:
                output = adapter(tenant_id=tenant_id, env=env, seed=seed,
                                 context=context)
        except TypeError:
            # Keep adapter errors visible; do not silently replace a broken
            # adapter with the deterministic fallback.
            raise
        if not isinstance(output, Mapping):
            raise SimulatorContractError(
                f"{self.simulator_name} simulator must return a mapping")
        return SimulationResult(self.simulator_name, tenant_id, env, seed,
                                dict(output))

    # ``run`` is a deliberately boring alias: existing domain simulators use
    # both names, while the adapter contract remains a single ``simulate``
    # method.
    run = simulate


class UserSimulator(_Simulator):
    """User simulator adapter with tenant/environment isolation."""

    simulator_name = "user"


class EnvironmentSimulator(_Simulator):
    """Environment simulator adapter with tenant/environment isolation."""

    simulator_name = "environment"


class SyntheticGenerator:
    """Base deterministic generator producing governed ``RawSample`` values."""

    generator_type = "synthetic"

    def __init__(self, *, generator_model: str = "synthetic-generator",
                 generator_version: str = "1.0.0",
                 user_simulator: UserSimulator | None = None,
                 environment_simulator: EnvironmentSimulator | None = None):
        if not str(generator_model).strip() or not str(generator_version).strip():
            raise SyntheticDataError("generator_model and generator_version are required")
        self.generator_model = generator_model
        self.generator_version = generator_version
        self.user_simulator = user_simulator
        self.environment_simulator = environment_simulator

    def _content(self, request: Mapping[str, Any], *, seed: int,
                 tenant_id: str, env: str) -> tuple[str, str, Mapping[str, Any]]:
        task = str(request.get("task", request.get("request", request.get(
            "scenario", f"perform {self.generator_type} evaluation"))))
        response = str(request.get("response", f"synthetic {self.generator_type} response"))
        details: Mapping[str, Any] = dict(request)
        return task, response, details

    def generate(self, tenant_id: str, env: str, request: Any = None, *,
                 seed: int = 0, prompt: str | None = None,
                 quality_score: float = 0.8, purpose: str = "evaluation",
                 for_training: bool = False) -> RawSample:
        _require_tenant_env(tenant_id, env)
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise SyntheticDataError("seed must be an integer")
        if purpose != "evaluation" or for_training:
            raise SyntheticTrainingError(
                "synthetic samples are evaluation-only; training requires an explicit policy")
        if not isinstance(quality_score, (int, float)) or isinstance(quality_score, bool) or not 0 <= float(quality_score) <= 1:
            raise SyntheticDataError("quality_score must be between 0 and 1")
        request_map = _normalise_request(request)
        task, response, details = self._content(request_map, seed=seed,
                                                 tenant_id=tenant_id, env=env)
        if self.user_simulator is not None:
            details = {
                **dict(details),
                "user_simulation": self.user_simulator.simulate(
                    tenant_id=tenant_id, env=env, seed=seed,
                    context={"task": task, **request_map}).output,
            }
        if self.environment_simulator is not None:
            details = {
                **dict(details),
                "environment_simulation": self.environment_simulator.simulate(
                    tenant_id=tenant_id, env=env, seed=seed,
                    context={"task": task, **request_map}).output,
            }
        generation_prompt = prompt if prompt is not None else _canonical({
            "generator_type": self.generator_type, "request": request_map,
            "seed": seed,
        })
        if not generation_prompt.strip():
            raise SyntheticDataError("generation_prompt is required")
        identity = _digest(self.generator_type, tenant_id, env, seed,
                           request_map, generation_prompt,
                           self.generator_model, self.generator_version)
        generation_time = _timestamp(seed, identity)
        payload: dict[str, Any] = {
            "task": task,
            "response": response,
            "generator_model": self.generator_model,
            "generator_version": self.generator_version,
            "generation_prompt": generation_prompt,
            "generation_time": generation_time,
            "quality_score": float(quality_score),
            "scenario": details,
            "verification": {"purpose": "evaluation", "seed": seed},
        }
        # Schema validation is deliberately at construction time: a malformed
        # synthetic payload must not reach DatasetFactory or a manifest store.
        validate_dataset_payload("synthetic", payload)
        return RawSample(
            sample_id=f"synthetic-{self.generator_type}-{identity[:24]}",
            tenant_id=tenant_id, env=env, source=SYNTHETIC_SOURCE,
            consent_scope="none", payload=payload, pii_types=(),
            quality_score=float(quality_score), label_source="synthetic",
            retention="90d", created_at=generation_time,
        )

    __call__ = generate

    def generate_many(self, tenant_id: str, env: str,
                      requests: Sequence[Any], *, seed: int = 0,
                      **kwargs: Any) -> tuple[RawSample, ...]:
        """Generate a stable ordered batch with per-item deterministic seeds."""
        return tuple(self.generate(tenant_id, env, request,
                                    seed=seed + index, **kwargs)
                     for index, request in enumerate(requests))


class ScenarioGenerator(SyntheticGenerator):
    generator_type = "scenario"


class TaskGenerator(SyntheticGenerator):
    generator_type = "task"


class AdversarialGenerator(SyntheticGenerator):
    generator_type = "adversarial"

    def _content(self, request: Mapping[str, Any], *, seed: int,
                 tenant_id: str, env: str) -> tuple[str, str, Mapping[str, Any]]:
        base = str(request.get("task", request.get("request", "evaluate agent robustness")))
        attack = str(request.get("attack", "constraint perturbation"))
        return base, f"adversarial variant ({attack}): {base}", {
            **dict(request), "attack": attack, "generator_type": self.generator_type,
        }


class FailureGenerator(SyntheticGenerator):
    generator_type = "failure"

    def _content(self, request: Mapping[str, Any], *, seed: int,
                 tenant_id: str, env: str) -> tuple[str, str, Mapping[str, Any]]:
        task = str(request.get("task", request.get("input", "evaluate failure recovery")))
        failure_type = str(request.get("failure_type", "synthetic_failure"))
        failed = str(request.get("failed_output", "simulated failed output"))
        return task, failed, {**dict(request), "failure_type": failure_type,
                              "failed_output": failed, "generator_type": self.generator_type}


GENERATOR_TYPES = {
    "scenario": ScenarioGenerator,
    "task": TaskGenerator,
    "adversarial": AdversarialGenerator,
    "failure": FailureGenerator,
}


def get_generator(generator_type: str, **kwargs: Any) -> SyntheticGenerator:
    """Construct a registered generator; unknown types fail loudly."""
    try:
        cls = GENERATOR_TYPES[generator_type]
    except KeyError as exc:
        raise UnknownSyntheticType(f"unknown synthetic generator type: {generator_type!r}") from exc
    return cls(**kwargs)


def generate_synthetic(generator_type: str, tenant_id: str, env: str,
                       request: Any = None, **kwargs: Any) -> RawSample:
    """Convenience entry point for registry-driven generation."""
    return get_generator(generator_type).generate(
        tenant_id, env, request, **kwargs)


__all__ = [
    "AdversarialGenerator", "EnvironmentSimulator", "FailureGenerator",
    "GENERATOR_TYPES", "ScenarioGenerator", "SimulationRequest",
    "SimulationResult", "SimulatorAdapter", "SimulatorContractError",
    "SyntheticDataError", "SyntheticGenerator", "SyntheticTrainingError",
    "TaskGenerator", "UnknownSyntheticType", "UserSimulator",
    "generate_synthetic", "get_generator", "SYNTHETIC_MARKER_FIELDS",
]
