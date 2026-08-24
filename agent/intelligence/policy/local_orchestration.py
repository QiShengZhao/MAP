"""Local-only 3F policy-learning orchestration boundary.

This module is intentionally a composition root, rather than another policy
engine.  It wires the existing Redis/Data API signal adapter to
``ContextualBandit``/``PolicyPipeline`` and lets ``ToolPolicyOptimizer`` own
OPE, the canonical gate and the candidate authority.  Only the existing 3D
``ExperimentServiceShadowAuthority`` may receive the resulting shadow *draft*.

The boundary is deliberately narrow and fail-closed:

* an atomic, injected pacing authority is required before replay starts;
* signal, tenant, environment, action-space and version identities must agree;
* only an L-A MODEL candidate can be produced by the downstream optimizer;
* a returned draft is never reported as a shadow observation or serving;
* RM/Process Reward objects are accepted as future injection seams, but are
  never called or represented as training consumption in this local path.

There is no router, training invocation, experiment execution, promotion, or
L-X mutation here.  In particular this module must not be used as a shortcut
around the canonical gate in :mod:`tool_policy_optimizer`.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Protocol

from agent.intelligence.policy.bandit import ContextualBandit
from agent.intelligence.policy.pipeline import PolicyPipeline
from agent.intelligence.policy.shadow_adapter import (
    ExperimentServiceShadowAuthority,
    PolicyShadowAdapter,
)
from agent.intelligence.policy.signal_adapter import RedisDataAPISignalFeatureAdapter
from agent.intelligence.policy.tool_policy_optimizer import (
    ToolPolicyOptimizationReport,
    ToolPolicyOptimizationRequest,
    ToolPolicyOptimizer,
)


class LocalPolicyOrchestrationError(ValueError):
    """The local composition root is misconfigured or received bad input."""


class LocalPolicyOrchestrationConflict(LocalPolicyOrchestrationError):
    """One idempotency key was reused with materially different replay input."""


def _identity(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= 160
            and all(ord(char) >= 32 for char in value))


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise LocalPolicyOrchestrationError("policy learning replay is invalid") from None


@dataclass(frozen=True, slots=True)
class PolicyLearningPacingRequest:
    """The complete identity which the external pacing authority reserves."""

    tenant_id: str
    env: str
    idempotency_key: str
    policy_version: str
    action_allowlist: tuple[str, ...]
    replay_fingerprint: str


@dataclass(frozen=True, slots=True)
class PolicyLearningPacingReceipt:
    """Strict, scope-bound outcome from the pacing authority."""

    approved: bool
    tenant_id: str
    env: str
    idempotency_key: str
    policy_version: str
    replay_fingerprint: str
    reason: str = ""
    pacing_ref: str = ""


class PolicyLearningPacingAuthority(Protocol):
    """Atomic reservation authority; it must deduplicate ``idempotency_key``."""

    def reserve_policy_learning(self, request: PolicyLearningPacingRequest) -> Any: ...


@dataclass(frozen=True, slots=True)
class RewardSignalInjection:
    """Future RM/Process Reward dependencies, intentionally not consumers.

    The local path has no real training consumer.  Keeping the dependencies as
    opaque values makes the integration point explicit without calling a model
    or falsely marking reward labels as consumed by policy training.
    """

    reward_model: Any | None = None
    process_reward_provider: Any | None = None

    def evidence(self) -> dict[str, Any]:
        return {
            "reward_model": "injected_not_consumed" if self.reward_model is not None
            else "not_injected",
            "process_reward": "injected_not_consumed"
            if self.process_reward_provider is not None else "not_injected",
            "training_consumed": False,
        }


class LocalPolicyPipelineFactory:
    """Build one scoped pipeline using the approved signal and 3D draft seams."""

    def __init__(self, *, signal_adapter: RedisDataAPISignalFeatureAdapter,
                 baseline_policy: Any, shadow_adapter: PolicyShadowAdapter,
                 seed: int, epsilon: float = 0.1,
                 learning_rate: float = 0.05, minimum_samples: int = 30,
                 estimator: str = "snips") -> None:
        if not isinstance(signal_adapter, RedisDataAPISignalFeatureAdapter):
            raise LocalPolicyOrchestrationError("registered signal adapter is required")
        if baseline_policy is None or not isinstance(shadow_adapter, PolicyShadowAdapter):
            raise LocalPolicyOrchestrationError("baseline and shadow adapter are required")
        if not isinstance(shadow_adapter.authority, ExperimentServiceShadowAuthority):
            raise LocalPolicyOrchestrationError("existing 3D experiment authority is required")
        if shadow_adapter.mode != "simulation":
            raise LocalPolicyOrchestrationError("local policy learning only permits simulation drafts")
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise LocalPolicyOrchestrationError("policy learning seed is invalid")
        self.signal_adapter = signal_adapter
        self.baseline_policy = baseline_policy
        self.shadow_adapter = shadow_adapter
        self.seed = seed
        self.epsilon = epsilon
        self.learning_rate = learning_rate
        self.minimum_samples = minimum_samples
        self.estimator = estimator

    def __call__(self, gate: Any) -> PolicyPipeline:
        # ``_ToolPolicyGate`` deliberately owns the canonical gate.  Reading
        # this private request is only a factory binding, never an alternate
        # admission path; the optimizer verifies the returned pipeline again.
        request = getattr(gate, "request", None)
        if type(request) is not ToolPolicyOptimizationRequest:
            raise LocalPolicyOrchestrationError("tool policy gate request is required")
        if (request.tenant_id != self.signal_adapter.tenant_id
                or request.env != self.signal_adapter.env):
            raise LocalPolicyOrchestrationError("signal adapter scope mismatch")
        try:
            version = int(request.policy_version)
        except (TypeError, ValueError):
            raise LocalPolicyOrchestrationError("policy version is invalid") from None
        if version < 1:
            raise LocalPolicyOrchestrationError("policy version is invalid")
        bandit = ContextualBandit(
            tenant_id=request.tenant_id, env=request.env,
            actions=request.action_allowlist, feature_adapter=self.signal_adapter,
            seed=self.seed, policy_version=version, epsilon=self.epsilon,
            learning_rate=self.learning_rate)
        return PolicyPipeline(
            bandit, baseline_policy=self.baseline_policy, gate_adapter=gate,
            shadow_adapter=self.shadow_adapter, minimum_samples=self.minimum_samples,
            estimator=self.estimator, learning_enabled=True)


@dataclass(frozen=True, slots=True)
class LocalPolicyLearningReport:
    """Honest outer-boundary result; a draft is never a serving decision."""

    tenant_id: str
    env: str
    idempotency_key: str
    pacing: PolicyLearningPacingReceipt | None
    tool_policy: ToolPolicyOptimizationReport | None
    blocked_reason: str | None
    reward_injection: Mapping[str, Any]

    @property
    def shadow_draft_submitted(self) -> bool:
        return bool(self.tool_policy and self.tool_policy.shadow_draft_submitted)

    @property
    def shadow_observed(self) -> bool:
        return False

    @property
    def serving_started(self) -> bool:
        return False

    @property
    def passed(self) -> bool:
        return False

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "env": self.env,
            "idempotency_key": self.idempotency_key,
            "pacing": asdict(self.pacing) if self.pacing is not None else None,
            "tool_policy": self.tool_policy.as_dict() if self.tool_policy else None,
            "blocked_reason": self.blocked_reason,
            "shadow_draft_submitted": self.shadow_draft_submitted,
            "shadow_observed": False,
            "serving_started": False,
            "reward_injection": dict(self.reward_injection),
        }


async def _call_pacing(authority: Any, request: PolicyLearningPacingRequest) -> Any:
    fn = getattr(authority, "reserve_policy_learning", authority)
    if not callable(fn):
        raise TypeError
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    result = fn(request=request) if (
        "request" in parameters and parameters["request"].kind.name == "KEYWORD_ONLY") else fn(request)
    return await result if inspect.isawaitable(result) else result


def _pacing_receipt(value: Any, request: PolicyLearningPacingRequest) -> PolicyLearningPacingReceipt | None:
    if type(value) is not PolicyLearningPacingReceipt:
        return None
    if (value.tenant_id != request.tenant_id or value.env != request.env
            or value.idempotency_key != request.idempotency_key
            or value.policy_version != request.policy_version
            or value.replay_fingerprint != request.replay_fingerprint):
        return None
    if type(value.approved) is not bool:
        return None
    if not all(_identity(item) for item in (
            value.tenant_id, value.idempotency_key, value.policy_version,
            value.replay_fingerprint)):
        return None
    if not isinstance(value.reason, str) or not isinstance(value.pacing_ref, str):
        return None
    return value


class LocalPolicyLearningOrchestrator:
    """Mandatory local boundary: pace -> Signal/OPE -> gate -> 3D draft.

    ``ToolPolicyOptimizer`` is retained as the only candidate/gate path.  This
    class refuses arbitrary factories so callers cannot silently replace the
    signal adapter or the 3D draft authority while still claiming this local
    governed flow.
    """

    def __init__(self, *, optimizer: ToolPolicyOptimizer,
                 pipeline_factory: LocalPolicyPipelineFactory,
                 pacing_authority: PolicyLearningPacingAuthority | Any,
                 reward_injection: RewardSignalInjection | None = None) -> None:
        if type(optimizer) is not ToolPolicyOptimizer:
            raise LocalPolicyOrchestrationError("tool policy optimizer is required")
        if not isinstance(pipeline_factory, LocalPolicyPipelineFactory):
            raise LocalPolicyOrchestrationError("local policy pipeline factory is required")
        if optimizer.pipeline_factory is not pipeline_factory:
            raise LocalPolicyOrchestrationError("optimizer factory binding is required")
        if pacing_authority is None:
            raise LocalPolicyOrchestrationError("policy learning pacing authority is required")
        if reward_injection is not None and type(reward_injection) is not RewardSignalInjection:
            raise LocalPolicyOrchestrationError("reward injection is invalid")
        self.optimizer = optimizer
        self.pipeline_factory = pipeline_factory
        self.pacing_authority = pacing_authority
        self.reward_injection = reward_injection or RewardSignalInjection()
        self._runs: dict[tuple[str, str, str], tuple[str, LocalPolicyLearningReport]] = {}

    @staticmethod
    def _fingerprint(request: ToolPolicyOptimizationRequest) -> str:
        if type(request) is not ToolPolicyOptimizationRequest:
            raise LocalPolicyOrchestrationError("tool policy request is required")
        try:
            publication = request.dataset_receipt.as_dict()
        except Exception:
            raise LocalPolicyOrchestrationError("tool policy publication is invalid") from None
        return hashlib.sha256(_canonical({
            "request_id": request.request_id, "tenant_id": request.tenant_id,
            "env": request.env, "actor_id": request.actor_id,
            "policy_version": request.policy_version,
            "publication": publication, "actions": request.action_allowlist,
            "events": request.replay_events, "minimum_safety": request.minimum_safety,
            "maximum_cost": request.maximum_cost,
        })).hexdigest()

    def _pacing_request(self, request: ToolPolicyOptimizationRequest,
                        fingerprint: str) -> PolicyLearningPacingRequest:
        if (request.tenant_id != self.pipeline_factory.signal_adapter.tenant_id
                or request.env != self.pipeline_factory.signal_adapter.env):
            raise LocalPolicyOrchestrationError("signal adapter scope mismatch")
        if request.env != "sim":
            raise LocalPolicyOrchestrationError("local policy learning is simulation-only")
        if not isinstance(request.action_allowlist, tuple) or not request.action_allowlist:
            raise LocalPolicyOrchestrationError("tool policy action allowlist is invalid")
        return PolicyLearningPacingRequest(
            tenant_id=request.tenant_id, env=request.env,
            idempotency_key=request.request_id, policy_version=request.policy_version,
            action_allowlist=request.action_allowlist, replay_fingerprint=fingerprint)

    async def run(self, request: ToolPolicyOptimizationRequest) -> LocalPolicyLearningReport:
        fingerprint = self._fingerprint(request)
        pace_request = self._pacing_request(request, fingerprint)
        cache_key = (request.tenant_id, request.env, request.request_id)
        previous = self._runs.get(cache_key)
        if previous is not None:
            if previous[0] != fingerprint:
                raise LocalPolicyOrchestrationConflict("policy learning idempotency conflict")
            return previous[1]
        try:
            receipt = _pacing_receipt(
                await _call_pacing(self.pacing_authority, pace_request), pace_request)
        except Exception:
            receipt = None
        if receipt is None or receipt.approved is not True:
            report = LocalPolicyLearningReport(
                tenant_id=request.tenant_id, env=request.env,
                idempotency_key=request.request_id, pacing=receipt,
                tool_policy=None, blocked_reason="policy_learning_pacing_rejected",
                reward_injection=self.reward_injection.evidence())
            self._runs[cache_key] = (fingerprint, report)
            return report
        try:
            tool_report = await self.optimizer.run(request)
        except Exception:
            # Do not leak a lower boundary exception: it may contain replay
            # input.  The outer report only states that no draft was accepted.
            tool_report = None
        report = LocalPolicyLearningReport(
            tenant_id=request.tenant_id, env=request.env,
            idempotency_key=request.request_id, pacing=receipt,
            tool_policy=tool_report,
            blocked_reason=(tool_report.blocked_reason if tool_report is not None
                            else "tool_policy_offline_evaluation_failed"),
            reward_injection=self.reward_injection.evidence())
        self._runs[cache_key] = (fingerprint, report)
        return report


__all__ = [
    "LocalPolicyLearningOrchestrator", "LocalPolicyLearningReport",
    "LocalPolicyOrchestrationConflict", "LocalPolicyOrchestrationError",
    "LocalPolicyPipelineFactory", "PolicyLearningPacingAuthority",
    "PolicyLearningPacingReceipt", "PolicyLearningPacingRequest",
    "RewardSignalInjection",
]
