"""Governed, offline-only Tool Policy Optimization seam.

This module joins existing authorities without inventing a training, serving,
or experiment system.  A completed 3E publication receipt is independently
verified as a frozen ``tool_use`` dataset; the existing :class:`PolicyPipeline`
does OPE; cost/safety guardrails precede the canonical ``gate_change`` plus a
human review receipt; and
the existing :class:`PolicyShadowAdapter` may create a *simulation draft*.
Draft submission is deliberately not shadow observation or production traffic.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Mapping, Protocol

from agent.engine.eval.change_gate import ChangeGateReport, gate_change
from agent.engine.eval.runner import Decider
from agent.engine.contracts import EvalSuite
from agent.engine.rsi.optimization_job import (
    CandidateEvaluation, OptimizationCandidate, OptimizationJob,
    OptimizationObjective,
)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.intelligence.dataset.publication import DatasetBuildPublicationReceipt
from agent.intelligence.policy.pipeline import PipelineReport, PolicyPipeline
from agent.intelligence.policy.shadow_adapter import PolicyShadowAdapter


class ToolPolicyOptimizationError(ValueError):
    """Stable, secret-free Tool Policy Optimization boundary error."""


class ToolPolicyOptimizationConflict(ToolPolicyOptimizationError):
    """An idempotency key was reused with changed governed evidence."""


_IDENTITY_MARKERS = (
    "secret", "token", "password", "passwd", "credential", "authorization",
    "api_key", "access_key", "private_key", "bearer", "cookie",
)
_HEX = frozenset("0123456789abcdef")
_SAFE_REVIEWER_ROLES = frozenset({"platform_admin", "tenant_admin"})
_MAX_REVIEW_FUTURE_SKEW = timedelta(minutes=5)
_DEFAULT_REVIEW_MAX_AGE = timedelta(hours=24)
_DATASET_FIELDS = frozenset(DatasetBuildPublicationReceipt.__dataclass_fields__)


def _identity(value: Any, *, limit: int = 160) -> bool:
    if not isinstance(value, str) or not value or len(value) > limit:
        return False
    if "://" in value or "@" in value or "\\" in value:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    return not any(marker in value.lower() for marker in _IDENTITY_MARKERS)


def _sha256(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))


def _aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 64 or any(ord(char) < 32 for char in value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _finite(value: Any) -> bool:
    return (type(value) in {int, float} and math.isfinite(float(value)))


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise ToolPolicyOptimizationError("tool policy replay evidence is invalid") from None


@dataclass(frozen=True, slots=True)
class ToolPolicyDatasetVerificationReceipt:
    tenant_id: str
    env: str
    dataset_id: str
    dataset_version_id: str
    version: int
    manifest_hash: str
    content_sha256: str
    row_count: int
    dataset_type: str
    frozen: bool
    verified: bool
    authority: str
    authority_version: str
    verified_at: str


@dataclass(frozen=True, slots=True)
class ToolPolicyReviewRequest:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    dataset_version_id: str
    dataset_version: int
    dataset_manifest_hash: str
    candidate_id: str
    policy_version: str
    action_allowlist: tuple[str, ...]
    suite_id: str
    suite_key: str
    lineage_id: str
    replay_fingerprint: str


@dataclass(frozen=True, slots=True)
class ToolPolicyReviewReceipt:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    dataset_version_id: str
    dataset_version: int
    dataset_manifest_hash: str
    candidate_id: str
    policy_version: str
    action_allowlist: tuple[str, ...]
    suite_id: str
    suite_key: str
    lineage_id: str
    replay_fingerprint: str
    approved: bool
    approval_ref: str
    reviewer_id: str
    reviewer_role: str
    reviewed_at: str


@dataclass(frozen=True, slots=True)
class ToolPolicyOptimizationRequest:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    policy_version: str
    dataset_receipt: DatasetBuildPublicationReceipt
    action_allowlist: tuple[str, ...]
    replay_events: tuple[Mapping[str, Any], ...]
    minimum_safety: float
    maximum_cost: float


@dataclass(frozen=True, slots=True)
class ToolPolicyOptimizationReport:
    request_id: str
    tenant_id: str
    env: str
    candidate_id: str
    offline_evaluated: bool
    gate_passed: bool
    human_reviewed: bool
    shadow_draft_submitted: bool
    shadow_observed: bool
    serving_started: bool
    blocked_reason: str | None
    lineage: Mapping[str, str]
    evidence: Mapping[str, Any]

    @property
    def passed(self) -> bool:
        """Never equate a draft with observed shadow success."""
        return False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ToolPolicyDatasetAuthority(Protocol):
    def verify_tool_use_dataset(self, receipt: DatasetBuildPublicationReceipt) -> Any: ...


class ToolPolicyReviewAuthority(Protocol):
    def review_tool_policy(self, request: ToolPolicyReviewRequest) -> Any: ...


PipelineFactory = Callable[[Any], PolicyPipeline]


def _request_valid(request: Any) -> bool:
    if type(request) is not ToolPolicyOptimizationRequest:
        return False
    if request.env != "sim":  # no automatic prod/L5 path in this local seam
        return False
    if not all(_identity(value) for value in (
            request.request_id, request.tenant_id, request.actor_id, request.policy_version)):
        return False
    if (type(request.action_allowlist) is not tuple or not request.action_allowlist
            or tuple(sorted(request.action_allowlist)) != request.action_allowlist
            or len(set(request.action_allowlist)) != len(request.action_allowlist)
            or not all(_identity(action) for action in request.action_allowlist)):
        return False
    if type(request.replay_events) is not tuple or not request.replay_events:
        return False
    if not all(type(event) is dict for event in request.replay_events):
        return False
    if not _finite(request.minimum_safety) or not _finite(request.maximum_cost):
        return False
    if not 0 <= float(request.minimum_safety) <= 1 or float(request.maximum_cost) < 0:
        return False
    return True


def _publication(value: Any, request: ToolPolicyOptimizationRequest) -> DatasetBuildPublicationReceipt:
    if type(value) is not DatasetBuildPublicationReceipt:
        raise ToolPolicyOptimizationError("tool policy dataset receipt is invalid")
    if frozenset(vars(value)) != _DATASET_FIELDS:
        raise ToolPolicyOptimizationError("tool policy dataset receipt is invalid")
    try:
        receipt = DatasetBuildPublicationReceipt(**value.as_dict())
    except Exception:
        raise ToolPolicyOptimizationError("tool policy dataset receipt is invalid") from None
    if (receipt.tenant_id != request.tenant_id or receipt.env != request.env
            or receipt.row_count != len(request.replay_events)
            or receipt.training_eligible is not True or receipt.completed is not True):
        raise ToolPolicyOptimizationError("tool policy dataset receipt scope is invalid")
    return receipt


def _same_dataset(receipt: ToolPolicyDatasetVerificationReceipt,
                  publication: DatasetBuildPublicationReceipt) -> bool:
    return (receipt.tenant_id == publication.tenant_id and receipt.env == publication.env
            and receipt.dataset_id == publication.dataset_id
            and receipt.dataset_version_id == publication.dataset_version_id
            and receipt.version == publication.version
            and receipt.manifest_hash == publication.manifest_hash
            and receipt.content_sha256 == publication.content_sha256
            and receipt.row_count == publication.row_count)


async def _call(value: Any, method: str, argument: Any) -> Any:
    fn = getattr(value, method, value)
    if not callable(fn):
        raise TypeError
    result = fn(argument)
    return await result if inspect.isawaitable(result) else result


class _ToolPolicyGate:
    """Pre-guardrails plus the canonical ``gate_change`` admission path.

    The candidate changes an offline policy/routing artifact, not the tool
    implementation or registry.  It is therefore an existing MODEL/L-A
    candidate; claiming TOOL/L-D would falsely represent this as new code.
    Human review remains an additional product-governance boundary.
    """

    def __init__(self, request: ToolPolicyOptimizationRequest,
                 publication: DatasetBuildPublicationReceipt,
                 reviewer: ToolPolicyReviewAuthority | Any, *, now: datetime,
                 review_max_age: timedelta, suite: EvalSuite, decider: Decider,
                 session: Any, request_fingerprint: str) -> None:
        self.request = request
        self.publication = publication
        self.reviewer = reviewer
        self.now = now
        self.review_max_age = review_max_age
        self.suite = suite
        self.decider = decider
        self.session = session
        self.request_fingerprint = request_fingerprint
        self.gate_report: ChangeGateReport | None = None
        self.review: ToolPolicyReviewReceipt | None = None
        self.candidate_job_id = ""

    def _blocked(self, candidate: OptimizationCandidate, reason: str,
                 canonical: ChangeGateReport | None = None) -> ChangeGateReport:
        self.gate_report = ChangeGateReport(
            approved=False, reason=reason, descriptor=candidate.descriptor,
            eval_report=canonical.eval_report if canonical is not None else None)
        return self.gate_report

    def _review_request(self, candidate: OptimizationCandidate,
                        report: PipelineReport) -> ToolPolicyReviewRequest | None:
        lineage_id = report.lineage.get("lineage_id") if isinstance(report.lineage, Mapping) else None
        replay = report.lineage.get("replay_fingerprint") if isinstance(report.lineage, Mapping) else None
        if not _identity(lineage_id) or not _sha256(replay):
            return None
        return ToolPolicyReviewRequest(
            request_id=self.request.request_id, tenant_id=self.request.tenant_id,
            env=self.request.env, actor_id=self.request.actor_id,
            dataset_id=self.publication.dataset_id,
            dataset_version_id=self.publication.dataset_version_id,
            dataset_version=self.publication.version,
            dataset_manifest_hash=self.publication.manifest_hash,
            candidate_id=candidate.candidate_id, policy_version=self.request.policy_version,
            action_allowlist=self.request.action_allowlist,
            suite_id="policy_pipeline", suite_key="policy_pipeline",
            lineage_id=lineage_id, replay_fingerprint=replay)

    def _review_valid(self, value: Any, expected: ToolPolicyReviewRequest) -> ToolPolicyReviewReceipt | None:
        if type(value) is not ToolPolicyReviewReceipt:
            return None
        fields = (
            "request_id", "tenant_id", "env", "actor_id", "dataset_id",
            "dataset_version_id", "dataset_version", "dataset_manifest_hash",
            "candidate_id", "policy_version", "action_allowlist", "suite_id",
            "suite_key", "lineage_id", "replay_fingerprint")
        if any(getattr(value, name) != getattr(expected, name) for name in fields):
            return None
        reviewed_at = _aware_time(value.reviewed_at)
        if (value.approved is not True or value.reviewer_role not in _SAFE_REVIEWER_ROLES
                or not all(_identity(item) for item in (value.approval_ref, value.reviewer_id))
                or reviewed_at is None):
            return None
        now = self.now.astimezone(timezone.utc)
        reviewed_at = reviewed_at.astimezone(timezone.utc)
        if reviewed_at > now + _MAX_REVIEW_FUTURE_SKEW or now - reviewed_at > self.review_max_age:
            return None
        return value

    @staticmethod
    def _job_id(request: ToolPolicyOptimizationRequest) -> str:
        digest = hashlib.sha256(
            f"{request.tenant_id}:{request.env}:{request.request_id}".encode()).hexdigest()
        return f"tool-policy-{digest[:48]}"

    @staticmethod
    def _json_object(value: Mapping[str, Any]) -> dict[str, Any]:
        """Canonical JSON projection for durable JSON-column comparisons."""
        return json.loads(_canonical(value).decode("utf-8"))

    def _governance_envelope(self, report: PipelineReport) -> dict[str, Any] | None:
        lineage = report.lineage if isinstance(report.lineage, Mapping) else {}
        replay_fingerprint = lineage.get("replay_fingerprint")
        if not _sha256(replay_fingerprint):
            return None
        return self._json_object({
            "schema_version": "tool-policy-governance.v1",
            "request_fingerprint": self.request_fingerprint,
            "tenant_id": self.request.tenant_id, "env": self.request.env,
            "request_id": self.request.request_id, "actor_id": self.request.actor_id,
            "policy_version": self.request.policy_version,
            "dataset_id": self.publication.dataset_id,
            "dataset_version_id": self.publication.dataset_version_id,
            "dataset_version": self.publication.version,
            "dataset_manifest_hash": self.publication.manifest_hash,
            "dataset_content_sha256": self.publication.content_sha256,
            "dataset_row_count": self.publication.row_count,
            "action_allowlist": list(self.request.action_allowlist),
            "replay_fingerprint": replay_fingerprint,
            "minimum_safety": self.request.minimum_safety,
            "maximum_cost": self.request.maximum_cost,
        })

    @staticmethod
    def _search_space_payload(candidate: OptimizationCandidate) -> dict[str, Any]:
        return {
            "bounds": {name: [lo, hi]
                       for name, (lo, hi) in candidate.search_space.bounds.items()},
            "choices": {name: list(values)
                        for name, values in candidate.search_space.choices.items()},
        }

    async def _persist_candidate(self, candidate: OptimizationCandidate,
                                 report: PipelineReport) -> bool:
        """Use the existing OptimizationJob persistence authority before 3D.

        A durable replay must match every candidate projection; a changed
        payload is rejected before ``persist_job`` can mutate an existing row.
        """
        try:
            from sqlalchemy import select
            from agent.domain.optimization_models import (
                OptimizationCandidateRecord, OptimizationJobRecord,
            )
            from agent.governance.optimization_repo import persist_job

            envelope = self._governance_envelope(report)
            if envelope is None:
                return False
            payload = self._json_object({
                **dict(candidate.payload), "tool_policy_governance": envelope,
            })
            persisted_candidate = replace(candidate, payload=payload)
            job_id = self._job_id(self.request)
            existing_job = await self.session.get(OptimizationJobRecord, job_id)
            existing = await self.session.scalar(select(OptimizationCandidateRecord).where(
                OptimizationCandidateRecord.tenant_id == self.request.tenant_id,
                OptimizationCandidateRecord.job_id == job_id,
                OptimizationCandidateRecord.candidate_key == candidate.candidate_id))
            if existing is not None:
                if (existing_job is None or existing_job.tenant_id != self.request.tenant_id
                        or existing_job.kind != "tool_policy_offline"
                        or existing_job.status != "closed"
                        or existing_job.objective_metric != "ope_reward"
                        or existing_job.objective_direction != "maximize"
                        or existing_job.objective_description != ""
                        or dict(existing_job.search_space or {})
                        != self._search_space_payload(persisted_candidate)
                        or existing.change_type != persisted_candidate.descriptor.change_type.value
                        or existing.rsi_level != persisted_candidate.descriptor.rsi_level.value
                        or existing.target != persisted_candidate.descriptor.target
                        or dict(existing.params or {}) != dict(persisted_candidate.params)
                        or dict(existing.payload or {}) != payload
                        or existing.status != "evaluated" or existing.applied is not False):
                    return False
                self.candidate_job_id = job_id
                return True
            if existing_job is not None:
                return False
            reward = report.metrics.get("reward") if isinstance(report.metrics, Mapping) else None
            if reward is None or not _finite(reward.candidate):
                return False
            job = OptimizationJob(
                job_id=job_id, kind="tool_policy_offline",
                objective=OptimizationObjective("ope_reward", "maximize"),
                search_space=persisted_candidate.search_space)
            job.start_search()
            job.add_candidate(persisted_candidate)
            job.record_evaluation(persisted_candidate.candidate_id,
                                  CandidateEvaluation(score=float(reward.candidate), reward=0.0))
            job.mark_evaluated()
            job.rank()
            job.close()
            await persist_job(self.session, job, tenant_id=self.request.tenant_id)
            persisted = await self.session.scalar(select(OptimizationCandidateRecord).where(
                OptimizationCandidateRecord.tenant_id == self.request.tenant_id,
                OptimizationCandidateRecord.job_id == job_id,
                OptimizationCandidateRecord.candidate_key == persisted_candidate.candidate_id))
            if (persisted is None or persisted.status != "evaluated"
                    or dict(persisted.payload or {}) != payload):
                return False
            self.candidate_job_id = job_id
            return True
        except Exception:
            return False

    async def evaluate(self, *, candidate: Any, events: tuple[Any, ...],
                       report: PipelineReport) -> ChangeGateReport | Mapping[str, bool]:
        del events
        if type(candidate) is not OptimizationCandidate or type(report) is not PipelineReport:
            return {"approved": False}
        if (candidate.descriptor.rsi_level is not SelfImproveLevel.L_A
                or candidate.descriptor.change_type.value != "model"
                or candidate.candidate_id != f"bandit:{self.request.tenant_id}:"
                f"{self.request.policy_version}:{self.request.request_id}"):
            return self._blocked(candidate, "tool_policy_candidate_invalid")
        payload = candidate.payload if isinstance(candidate.payload, Mapping) else {}
        state = payload.get("state") if isinstance(payload, Mapping) else None
        if (payload.get("tenant_id") != self.request.tenant_id or payload.get("env") != self.request.env
                or str(payload.get("policy_version", "")) != self.request.policy_version
                or payload.get("serving_enabled") is not False or not isinstance(state, Mapping)
                or tuple(sorted(state.get("counts", {}))) != self.request.action_allowlist):
            return self._blocked(candidate, "tool_policy_candidate_scope_invalid")
        safety = report.metrics.get("safety") if isinstance(report.metrics, Mapping) else None
        cost = report.metrics.get("cost") if isinstance(report.metrics, Mapping) else None
        if safety is None or cost is None:
            return self._blocked(candidate, "tool_policy_offline_evidence_missing")
        if (safety.candidate_confidence[0] < float(self.request.minimum_safety)
                or cost.candidate_confidence[1] > float(self.request.maximum_cost)):
            return self._blocked(candidate, "tool_policy_guardrail_rejected")
        try:
            canonical = await gate_change(candidate.descriptor, self.suite, self.decider)
        except Exception:
            return self._blocked(candidate, "tool_policy_canonical_gate_unavailable")
        if canonical.approved is not True:
            self.gate_report = canonical
            return canonical
        review_request = self._review_request(candidate, report)
        if review_request is None or self.reviewer is None:
            return self._blocked(candidate, "tool_policy_human_review_required", canonical)
        try:
            reviewed = self._review_valid(
                await _call(self.reviewer, "review_tool_policy", review_request), review_request)
        except Exception:
            reviewed = None
        if reviewed is None:
            return self._blocked(candidate, "tool_policy_human_review_rejected", canonical)
        if not await self._persist_candidate(candidate, report):
            return self._blocked(candidate, "tool_policy_candidate_authority_rejected", canonical)
        self.review = reviewed
        self.gate_report = canonical
        return canonical


class ToolPolicyOptimizer:
    """Offline Tool Policy Optimization orchestrator; never starts serving."""

    def __init__(self, *, dataset_authority: ToolPolicyDatasetAuthority | Any | None,
                 pipeline_factory: PipelineFactory | None,
                 human_review_authority: ToolPolicyReviewAuthority | Any | None,
                 allowed_actions: tuple[str, ...],
                 candidate_session: Any,
                 canonical_suite: EvalSuite | None,
                 canonical_decider: Decider | None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 review_max_age: timedelta = _DEFAULT_REVIEW_MAX_AGE) -> None:
        if (dataset_authority is None or pipeline_factory is None or not callable(pipeline_factory)
                or candidate_session is None or type(canonical_suite) is not EvalSuite
                or canonical_decider is None or not callable(canonical_decider)):
            raise ToolPolicyOptimizationError("tool policy authority is required")
        if (type(allowed_actions) is not tuple or not allowed_actions
                or tuple(sorted(allowed_actions)) != allowed_actions
                or len(set(allowed_actions)) != len(allowed_actions)
                or not all(_identity(action) for action in allowed_actions)):
            raise ToolPolicyOptimizationError("tool policy action allowlist is invalid")
        if not callable(clock) or not isinstance(review_max_age, timedelta) or review_max_age <= timedelta(0):
            raise ToolPolicyOptimizationError("tool policy review configuration is invalid")
        self.dataset_authority = dataset_authority
        self.pipeline_factory = pipeline_factory
        self.human_review_authority = human_review_authority
        self.allowed_actions = allowed_actions
        self.candidate_session = candidate_session
        self.canonical_suite = canonical_suite
        self.canonical_decider = canonical_decider
        self.clock = clock
        self.review_max_age = review_max_age
        self._runs: dict[tuple[str, str, str], tuple[str, ToolPolicyOptimizationReport]] = {}

    async def _verify_dataset(self, request: ToolPolicyOptimizationRequest,
                              publication: DatasetBuildPublicationReceipt) -> ToolPolicyDatasetVerificationReceipt:
        try:
            value = await _call(self.dataset_authority, "verify_tool_use_dataset", publication)
        except Exception:
            raise ToolPolicyOptimizationError("tool policy dataset authority unavailable") from None
        if type(value) is not ToolPolicyDatasetVerificationReceipt or not _same_dataset(value, publication):
            raise ToolPolicyOptimizationError("tool policy dataset authority receipt is invalid")
        if (type(value.version) is not int or type(value.row_count) is not int
                or not _sha256(value.manifest_hash) or not _sha256(value.content_sha256)
                or value.dataset_type != "tool_use" or value.frozen is not True or value.verified is not True
                or not _identity(value.authority) or not _identity(value.authority_version)
                or _aware_time(value.verified_at) is None):
            raise ToolPolicyOptimizationError("tool policy dataset authority receipt is invalid")
        return value

    @staticmethod
    def _fingerprint(request: ToolPolicyOptimizationRequest,
                     publication: DatasetBuildPublicationReceipt) -> str:
        return hashlib.sha256(_canonical({
            "request_id": request.request_id, "tenant_id": request.tenant_id,
            "env": request.env, "actor_id": request.actor_id,
            "policy_version": request.policy_version,
            "publication": publication.as_dict(), "actions": request.action_allowlist,
            "events": request.replay_events, "minimum_safety": request.minimum_safety,
            "maximum_cost": request.maximum_cost,
        })).hexdigest()

    @staticmethod
    def _base_report(request: ToolPolicyOptimizationRequest, *, candidate_id: str = "",
                     offline_evaluated: bool = False, gate_passed: bool = False,
                     human_reviewed: bool = False, draft: bool = False,
                     reason: str | None = None, lineage: Mapping[str, str] | None = None,
                     evidence: Mapping[str, Any] | None = None) -> ToolPolicyOptimizationReport:
        return ToolPolicyOptimizationReport(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            candidate_id=candidate_id, offline_evaluated=offline_evaluated,
            gate_passed=gate_passed, human_reviewed=human_reviewed,
            shadow_draft_submitted=draft, shadow_observed=False, serving_started=False,
            blocked_reason=reason, lineage=dict(lineage or {}), evidence=dict(evidence or {}))

    async def run(self, request: ToolPolicyOptimizationRequest) -> ToolPolicyOptimizationReport:
        if not _request_valid(request):
            raise ToolPolicyOptimizationError("tool policy optimization request is invalid")
        if request.action_allowlist != self.allowed_actions:
            raise ToolPolicyOptimizationError("tool policy action allowlist is invalid")
        publication = _publication(request.dataset_receipt, request)
        fingerprint = self._fingerprint(request, publication)
        cache_key = (request.tenant_id, request.env, request.request_id)
        previous = self._runs.get(cache_key)
        if previous is not None:
            if previous[0] != fingerprint:
                raise ToolPolicyOptimizationConflict("tool policy idempotency conflict")
            return previous[1]
        dataset = await self._verify_dataset(request, publication)
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ToolPolicyOptimizationError("tool policy clock is invalid")
        gate = _ToolPolicyGate(
            request, publication, self.human_review_authority, now=now,
            review_max_age=self.review_max_age, suite=self.canonical_suite,
            decider=self.canonical_decider, session=self.candidate_session,
            request_fingerprint=fingerprint)
        try:
            pipeline = self.pipeline_factory(gate)
        except Exception:
            raise ToolPolicyOptimizationError("tool policy pipeline unavailable") from None
        if (type(pipeline) is not PolicyPipeline or pipeline.gate_adapter is not gate
                or type(pipeline.shadow_adapter) is not PolicyShadowAdapter
                or pipeline.shadow_adapter.mode != "simulation"
                or pipeline.learning_enabled is not True
                or pipeline.bandit.tenant_id != request.tenant_id
                or pipeline.bandit.env != request.env
                or str(pipeline.bandit.policy_version) != request.policy_version
                or tuple(sorted(pipeline.bandit.actions)) != request.action_allowlist):
            raise ToolPolicyOptimizationError("tool policy pipeline contract is invalid")
        try:
            pipeline_report = await pipeline.run(request.replay_events,
                                                 idempotency_key=request.request_id)
        except Exception:
            result = self._base_report(request, reason="tool_policy_offline_evaluation_failed")
            self._runs[cache_key] = (fingerprint, result)
            return result
        lineage = {
            "dataset_id": dataset.dataset_id,
            "dataset_version_id": dataset.dataset_version_id,
            "dataset_version": str(dataset.version),
            "dataset_manifest_hash": dataset.manifest_hash,
            "dataset_content_sha256": dataset.content_sha256,
            "dataset_authority": dataset.authority,
            "dataset_authority_version": dataset.authority_version,
            "tool_policy_request_fingerprint": fingerprint,
            **{key: value for key, value in pipeline_report.lineage.items()
               if key in {"lineage_id", "replay_fingerprint", "tenant_id", "env"}},
        }
        gate_receipt = gate.gate_report
        candidate_id = pipeline_report.candidate_id
        if (gate_receipt is None or pipeline_report.gate_report is not gate_receipt
                or pipeline_report.gate_passed is not gate_receipt.approved):
            result = self._base_report(request, candidate_id=candidate_id,
                                       offline_evaluated=pipeline_report.sufficient_data,
                                       reason="tool_policy_gate_contract_invalid", lineage=lineage)
        elif gate_receipt.approved is not True:
            canonical_eval = gate_receipt.eval_report
            result = self._base_report(request, candidate_id=candidate_id,
                                       offline_evaluated=True,
                                       reason=gate_receipt.reason, lineage=lineage,
                                       evidence={"minimum_safety": request.minimum_safety,
                                                 "maximum_cost": request.maximum_cost,
                                                 "canonical_gate": gate_receipt.reason,
                                                 "canonical_held_out_count": (
                                                     canonical_eval.held_out_count
                                                     if canonical_eval is not None else 0)})
        else:
            submitted = (isinstance(pipeline_report.shadow_report, Mapping)
                         and pipeline_report.shadow_report.get("submitted") is True
                         and pipeline_report.shadow_report.get("reason")
                         == "shadow_submitted_pending_observation")
            if submitted:
                try:
                    # The existing 3D authority flushes a draft but leaves
                    # transaction ownership to its caller.  This seam owns
                    # the candidate→draft handoff, so a returned submission
                    # must be durable before another optimizer/session can
                    # replay it.  Do not claim a draft on commit failure.
                    await self.candidate_session.commit()
                except Exception:
                    submitted = False
            result = self._base_report(
                request, candidate_id=candidate_id, offline_evaluated=True,
                gate_passed=True, human_reviewed=gate.review is not None, draft=submitted,
                reason=("shadow_draft_pending_observation" if submitted
                        else "tool_policy_shadow_draft_rejected"), lineage=lineage,
                evidence={"minimum_safety": request.minimum_safety,
                          "maximum_cost": request.maximum_cost,
                          "canonical_gate": gate_receipt.reason,
                          "candidate_job_id": gate.candidate_job_id,
                          "shadow_submission_only": True,
                          "dataset_row_count": dataset.row_count})
        self._runs[cache_key] = (fingerprint, result)
        return result


__all__ = [
    "ToolPolicyDatasetAuthority", "ToolPolicyDatasetVerificationReceipt",
    "ToolPolicyOptimizationConflict", "ToolPolicyOptimizationError",
    "ToolPolicyOptimizationReport", "ToolPolicyOptimizationRequest",
    "ToolPolicyOptimizer", "ToolPolicyReviewAuthority", "ToolPolicyReviewReceipt",
    "ToolPolicyReviewRequest",
]
