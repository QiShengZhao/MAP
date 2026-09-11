"""Fail-closed 3C2-3 proposal -> 3D Experiment *draft* boundary.

Workflow planning has no ``ChangeType.WORKFLOW`` apply lane.  This adapter
therefore deliberately has one effect only: after independent replayable
evaluation evidence, a one-time gate receipt, and a human-review receipt have
all been bound to the same proposal, it asks an injected 3D authority to make
a ``draft`` (or report that the draft was ``submitted``).  It contains no
runner, assignment, promotion, execution, or apply call.

The current 3D schema does not yet have first-class workflow-version/evidence
columns.  Keeping that projection behind ``WorkflowExperimentDraftAuthority``
prevents the optimizer from smuggling those facts into an unrelated table or
pretending a draft is an applied WorkflowDef.  A future authority may persist
the envelope, but it must keep this exact receipt contract.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from numbers import Real
from typing import Any, Mapping, Protocol
from urllib.parse import parse_qsl, urlsplit

from agent.engine.contracts import ContractError, EvalSuite
from agent.engine.eval.change_gate import (ChangeDescriptor, ChangeGateReport,
                                           ChangeType, gate_change)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import (CandidateEvaluation,
                                               OptimizationCandidate,
                                               OptimizationJob,
                                               OptimizationObjective,
                                               SearchSpace)
from agent.engine.rsi.workflow_path import WorkflowProposal


class WorkflowExperimentDraftSubmissionError(ValueError):
    """Stable, non-sensitive error at the proposal-to-draft boundary."""


_SCOPE_FIELDS = (
    "tenant_id", "env", "workflow_id", "workflow_version", "candidate_id",
    "evaluation_id", "lineage_id",
)
_REQUEST_FIELDS = _SCOPE_FIELDS + ("idempotency_key",)
_SAFE_REVIEW_ROLES = frozenset({"platform_admin", "tenant_admin"})
_MAX_REVIEW_FUTURE_SKEW = timedelta(minutes=5)
_SENSITIVE_WORD = re.compile(
    r"(?:bearer\s+|(?:secret|token|password|credential|authorization|api[_-]?key)"
    r"(?:\s*[:=]|\b))", re.IGNORECASE)
_SENSITIVE_QUERY_KEY = re.compile(
    r"(?:secret|token|password|credential|authorization|api[_-]?key|signature|sig)",
    re.IGNORECASE)
_SHA256_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _text(value: Any, _name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowExperimentDraftSubmissionError("workflow draft identity is incomplete")
    return value.strip()


def _safe_text(value: Any, name: str) -> str:
    """Reject credentials in every externally supplied identity/reference."""
    text = _text(value, name)
    if _SENSITIVE_WORD.search(text):
        raise WorkflowExperimentDraftSubmissionError("workflow draft identity is unsafe")
    parsed = urlsplit(text)
    if parsed.scheme and (parsed.username is not None or parsed.password is not None):
        raise WorkflowExperimentDraftSubmissionError("workflow draft identity is unsafe")
    if parsed.scheme and any(_SENSITIVE_QUERY_KEY.search(key)
                             for key, _ in parse_qsl(parsed.query,
                                                     keep_blank_values=True)):
        raise WorkflowExperimentDraftSubmissionError("workflow draft identity is unsafe")
    return text


def _version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WorkflowExperimentDraftSubmissionError("workflow draft version is invalid")
    return value


def _aware_time(value: Any) -> datetime:
    value = _safe_text(value, "confirmed_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WorkflowExperimentDraftSubmissionError("human review time is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WorkflowExperimentDraftSubmissionError("human review time is invalid")
    return parsed


def _mapping_or_instance(value: Any, cls: type[Any], message: str) -> Any:
    if isinstance(value, cls):
        return value
    if isinstance(value, Mapping):
        if frozenset(value) != frozenset(cls.__dataclass_fields__):
            raise WorkflowExperimentDraftSubmissionError(message)
        try:
            return cls(**dict(value))
        except (TypeError, ValueError) as exc:
            raise WorkflowExperimentDraftSubmissionError(message) from exc
    raise WorkflowExperimentDraftSubmissionError(message)


@dataclass(frozen=True)
class WorkflowExperimentDraftRequest:
    """All identity needed to turn one concrete proposal into a 3D draft."""

    proposal: WorkflowProposal
    tenant_id: str
    env: str
    workflow_id: str
    workflow_version: int
    candidate_id: str
    evaluation_id: str
    idempotency_key: str
    lineage_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, WorkflowProposal):
            raise ContractError("workflow experiment draft requires a WorkflowProposal")
        for name in ("tenant_id", "workflow_id", "candidate_id", "evaluation_id",
                     "idempotency_key", "lineage_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ContractError("workflow experiment draft identity is incomplete")
            try:
                _safe_text(value, name)
            except WorkflowExperimentDraftSubmissionError as exc:
                raise ContractError("workflow experiment draft identity is unsafe") from exc
        if self.env not in {"sim", "prod"}:
            raise ContractError("workflow experiment draft environment is invalid")
        if isinstance(self.workflow_version, bool) or not isinstance(self.workflow_version, int) \
                or self.workflow_version < 1:
            raise ContractError("workflow experiment draft version is invalid")
        proposed = self.proposal.change.new_structure
        if (proposed.workflow_id != self.workflow_id
                or proposed.version != self.workflow_version):
            raise ContractError("workflow experiment draft does not match its proposal")

    def binding(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _REQUEST_FIELDS} | {
            "proposal_id": self.proposal.proposal_id,
            "proposal_fingerprint": self.proposal_fingerprint,
        }

    @property
    def proposal_fingerprint(self) -> str:
        """Bind receipts to the actual topology, not merely ``workflow:vN``.

        ``WorkflowProposal.proposal_id`` intentionally names a lineage slot;
        two competing topology proposals could otherwise share it.  The
        authority receipts therefore carry this content fingerprint too.
        """
        old = self.proposal.change.old_structure
        new = self.proposal.change.new_structure
        material = {
            "proposal_id": self.proposal.proposal_id,
            "old": {"version": old.version, "nodes": old.node_signature,
                    "edges": old.edge_signature},
            "new": {"version": new.version, "nodes": new.node_signature,
                    "edges": new.edge_signature},
            "evidence": self.proposal.evidence_citation(),
            "rationale": self.proposal.rationale,
            "critic_available": self.proposal.critic.available,
            "critic_objection": (self.proposal.critic.objection.reason
                                  if self.proposal.critic.objection else ""),
        }
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return "workflow-proposal-v1:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkflowDraftEvidenceReceipt:
    """A durable, replayable evaluation evidence reference—not an assertion."""

    evidence_id: str
    evidence_digest: str
    replay_ref: str
    tenant_id: str
    env: str
    workflow_id: str
    workflow_version: int
    candidate_id: str
    evaluation_id: str
    lineage_id: str
    proposal_id: str
    proposal_fingerprint: str


@dataclass(frozen=True)
class WorkflowGateReceipt:
    """One approved gate receipt, bound to exactly one submission identity."""

    gate_receipt_id: str
    approved: bool
    tenant_id: str
    env: str
    workflow_id: str
    workflow_version: int
    candidate_id: str
    evaluation_id: str
    evidence_id: str
    idempotency_key: str
    lineage_id: str
    proposal_id: str
    proposal_fingerprint: str


@dataclass(frozen=True)
class WorkflowHumanReviewReceipt:
    """Typed human acknowledgement; bare booleans cannot cross this boundary."""

    review_receipt_id: str
    approved: bool
    confirmed_by: str
    confirmed_at: str
    actor_role: str
    tenant_id: str
    env: str
    workflow_id: str
    workflow_version: int
    candidate_id: str
    evaluation_id: str
    evidence_id: str
    idempotency_key: str
    lineage_id: str
    proposal_id: str
    proposal_fingerprint: str


@dataclass(frozen=True)
class WorkflowExperimentDraftReceipt:
    """The only successful result: persisted draft or a draft submission replay."""

    experiment_id: str
    status: str
    request_fingerprint: str
    tenant_id: str
    env: str
    workflow_id: str
    workflow_version: int
    candidate_id: str
    evaluation_id: str
    proposal_id: str
    proposal_fingerprint: str
    evidence_id: str
    gate_receipt_id: str
    review_receipt_id: str
    idempotency_key: str
    lineage_id: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class WorkflowExperimentDraftAuthority(Protocol):
    """3D write boundary.  It must not run/assign/promote the experiment."""

    def create_workflow_draft(
            self, request: WorkflowExperimentDraftRequest,
            evidence: WorkflowDraftEvidenceReceipt, gate: WorkflowGateReceipt,
            review: WorkflowHumanReviewReceipt) -> Any: ...


class WorkflowExperimentDraftAdapter:
    """Validate every authority fact before asking 3D for one draft.

    ``_gate_slots`` intentionally lives at this boundary: a receipt may replay
    the identical idempotency request, but cannot approve a second submission.
    Durable cross-process idempotency remains the responsibility of the
    injected 3D authority and is echoed back in its receipt fingerprint.
    """

    def __init__(self, authority: WorkflowExperimentDraftAuthority | Any | None, *,
                 allowed_review_roles: set[str] | frozenset[str] = _SAFE_REVIEW_ROLES,
                 clock: Any = lambda: datetime.now(timezone.utc),
                 review_max_age: Real = 24 * 60 * 60) -> None:
        self.authority = authority
        self._gate_slots: dict[str, str] = {}
        if not isinstance(allowed_review_roles, (set, frozenset)):
            raise WorkflowExperimentDraftSubmissionError("workflow review roles are invalid")
        roles = frozenset(allowed_review_roles)
        if not roles or not roles <= _SAFE_REVIEW_ROLES:
            raise WorkflowExperimentDraftSubmissionError("workflow review roles are invalid")
        if not callable(clock):
            raise WorkflowExperimentDraftSubmissionError("workflow review clock is invalid")
        if (isinstance(review_max_age, bool) or not isinstance(review_max_age, Real)
                or not isfinite(float(review_max_age)) or float(review_max_age) <= 0):
            raise WorkflowExperimentDraftSubmissionError("workflow review max age is invalid")
        self.allowed_review_roles = roles
        self.clock = clock
        self.review_max_age = timedelta(seconds=float(review_max_age))

    @staticmethod
    def fingerprint(request: WorkflowExperimentDraftRequest,
                    evidence: WorkflowDraftEvidenceReceipt,
                    gate: WorkflowGateReceipt,
                    review: WorkflowHumanReviewReceipt) -> str:
        material = {
            "request": request.binding(), "evidence": asdict(evidence),
            "gate": asdict(gate), "review": asdict(review),
        }
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return "workflow-draft-v1:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_evidence(value: Any, request: WorkflowExperimentDraftRequest) -> WorkflowDraftEvidenceReceipt:
        evidence = _mapping_or_instance(value, WorkflowDraftEvidenceReceipt,
                                        "workflow evidence receipt is invalid")
        for name in ("evidence_id", "replay_ref"):
            _safe_text(getattr(evidence, name), name)
        if not isinstance(evidence.evidence_digest, str) or not _SHA256_DIGEST.fullmatch(
                evidence.evidence_digest):
            raise WorkflowExperimentDraftSubmissionError("workflow evidence digest is invalid")
        for name in _SCOPE_FIELDS:
            if getattr(evidence, name) != getattr(request, name):
                raise WorkflowExperimentDraftSubmissionError("workflow evidence receipt scope mismatch")
        if (evidence.proposal_id != request.proposal.proposal_id
                or evidence.proposal_fingerprint != request.proposal_fingerprint):
            raise WorkflowExperimentDraftSubmissionError("workflow evidence receipt proposal mismatch")
        _version(evidence.workflow_version)
        return evidence

    @staticmethod
    def _validate_gate(value: Any, request: WorkflowExperimentDraftRequest,
                       evidence: WorkflowDraftEvidenceReceipt) -> WorkflowGateReceipt:
        gate = _mapping_or_instance(value, WorkflowGateReceipt,
                                    "workflow gate receipt is invalid")
        if gate.approved is not True:
            raise WorkflowExperimentDraftSubmissionError("workflow gate receipt was not approved")
        for name in ("gate_receipt_id", "evidence_id", "idempotency_key"):
            _text(getattr(gate, name), name)
        for name in _REQUEST_FIELDS:
            if getattr(gate, name) != getattr(request, name):
                raise WorkflowExperimentDraftSubmissionError("workflow gate receipt scope mismatch")
        if gate.evidence_id != evidence.evidence_id:
            raise WorkflowExperimentDraftSubmissionError("workflow gate receipt evidence mismatch")
        if (gate.proposal_id != request.proposal.proposal_id
                or gate.proposal_fingerprint != request.proposal_fingerprint):
            raise WorkflowExperimentDraftSubmissionError("workflow gate receipt proposal mismatch")
        _version(gate.workflow_version)
        return gate

    @staticmethod
    def _validate_review(value: Any, request: WorkflowExperimentDraftRequest,
                         evidence: WorkflowDraftEvidenceReceipt, *, now: datetime,
                         review_max_age: timedelta,
                         allowed_roles: frozenset[str]) -> WorkflowHumanReviewReceipt:
        review = _mapping_or_instance(value, WorkflowHumanReviewReceipt,
                                      "workflow human review receipt is invalid")
        if review.approved is not True:
            raise WorkflowExperimentDraftSubmissionError("workflow human review was not approved")
        for name in ("review_receipt_id", "confirmed_by", "actor_role", "evidence_id",
                     "idempotency_key"):
            _safe_text(getattr(review, name), name)
        reviewed_at = _aware_time(review.confirmed_at)
        if review.actor_role not in allowed_roles:
            raise WorkflowExperimentDraftSubmissionError("workflow human review role is not allowed")
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise WorkflowExperimentDraftSubmissionError("workflow review clock is invalid")
        if (reviewed_at > now + _MAX_REVIEW_FUTURE_SKEW
                or now - reviewed_at > review_max_age):
            raise WorkflowExperimentDraftSubmissionError("workflow human review time is outside acceptance window")
        for name in _REQUEST_FIELDS:
            if getattr(review, name) != getattr(request, name):
                raise WorkflowExperimentDraftSubmissionError("workflow human review receipt scope mismatch")
        if review.evidence_id != evidence.evidence_id:
            raise WorkflowExperimentDraftSubmissionError("workflow human review evidence mismatch")
        if (review.proposal_id != request.proposal.proposal_id
                or review.proposal_fingerprint != request.proposal_fingerprint):
            raise WorkflowExperimentDraftSubmissionError("workflow human review receipt proposal mismatch")
        _version(review.workflow_version)
        return review

    @staticmethod
    def _validate_authority_receipt(value: Any, request: WorkflowExperimentDraftRequest,
                                    evidence: WorkflowDraftEvidenceReceipt,
                                    gate: WorkflowGateReceipt,
                                    review: WorkflowHumanReviewReceipt) -> WorkflowExperimentDraftReceipt:
        receipt = _mapping_or_instance(value, WorkflowExperimentDraftReceipt,
                                       "workflow draft authority receipt is invalid")
        for name in ("experiment_id", "request_fingerprint", "proposal_id", "evidence_id",
                     "gate_receipt_id", "review_receipt_id", "idempotency_key"):
            _safe_text(getattr(receipt, name), name)
        if receipt.status not in {"draft", "submitted"}:
            raise WorkflowExperimentDraftSubmissionError("workflow draft authority receipt is invalid")
        expected = {
            **request.binding(), "evidence_id": evidence.evidence_id,
            "gate_receipt_id": gate.gate_receipt_id,
            "review_receipt_id": review.review_receipt_id,
            "request_fingerprint": WorkflowExperimentDraftAdapter.fingerprint(
                request, evidence, gate, review),
        }
        for name, expected_value in expected.items():
            if getattr(receipt, name) != expected_value:
                raise WorkflowExperimentDraftSubmissionError("workflow draft authority receipt is invalid")
        _version(receipt.workflow_version)
        return receipt

    async def submit(self, request: WorkflowExperimentDraftRequest, *, evidence: Any,
                     gate: Any, review: Any) -> WorkflowExperimentDraftReceipt:
        if not isinstance(request, WorkflowExperimentDraftRequest):
            raise WorkflowExperimentDraftSubmissionError("workflow draft request is invalid")
        if self.authority is None:
            raise WorkflowExperimentDraftSubmissionError("workflow draft authority is unavailable")
        valid_evidence = self._validate_evidence(evidence, request)
        valid_gate = self._validate_gate(gate, request, valid_evidence)
        valid_review = self._validate_review(
            review, request, valid_evidence, now=self.clock(),
            review_max_age=self.review_max_age,
            allowed_roles=self.allowed_review_roles)
        fingerprint = self.fingerprint(request, valid_evidence, valid_gate, valid_review)
        consumed = self._gate_slots.get(valid_gate.gate_receipt_id)
        if consumed is not None and consumed != fingerprint:
            raise WorkflowExperimentDraftSubmissionError("workflow gate receipt is already bound")

        method = getattr(self.authority, "create_workflow_draft", None)
        if not callable(method):
            raise WorkflowExperimentDraftSubmissionError("workflow draft authority is unavailable")
        # Pick a supported DI shape before calling; never retry a write after
        # TypeError because an authority may have persisted the draft already.
        try:
            parameters = inspect.signature(method).parameters
        except (TypeError, ValueError):
            parameters = {}
        if all(name in parameters for name in ("request", "evidence", "gate", "review")):
            result = method(request=request, evidence=valid_evidence,
                            gate=valid_gate, review=valid_review)
        else:
            result = method(request, valid_evidence, valid_gate, valid_review)
        if inspect.isawaitable(result):
            result = await result
        receipt = self._validate_authority_receipt(result, request, valid_evidence,
                                                   valid_gate, valid_review)
        self._gate_slots[valid_gate.gate_receipt_id] = fingerprint
        return receipt


class ExperimentServiceWorkflowDraftAuthority:
    """Persist the strict envelope in the existing 3D Experiment authority.

    The deterministic 3D experiment name is the durable idempotency slot.
    Creation uses only ``simulation`` plus two non-serving variants, therefore
    this is a description/draft integration—not a Workflow execution path.
    """

    def __init__(self, session: Any, *, domain: str = "workflow",
                 unit_type: str = "tenant", created_by: str =
                 "workflow-experiment-draft-adapter") -> None:
        self.session = session
        self.domain = domain
        self.unit_type = unit_type
        self.created_by = created_by

    @staticmethod
    def _name(request: WorkflowExperimentDraftRequest) -> str:
        material = f"{request.tenant_id}:{request.env}:{request.idempotency_key}"
        return "workflow-draft-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]

    @staticmethod
    def _metadata(request: WorkflowExperimentDraftRequest,
                  evidence: WorkflowDraftEvidenceReceipt,
                  gate: WorkflowGateReceipt,
                  review: WorkflowHumanReviewReceipt) -> dict[str, Any]:
        return {
            "shadow_only": True, "serving_enabled": False,
            "workflow_draft_submission": {
                "request": request.binding(), "evidence": asdict(evidence),
                "gate": asdict(gate), "review": asdict(review),
                "request_fingerprint": WorkflowExperimentDraftAdapter.fingerprint(
                    request, evidence, gate, review),
            },
        }

    async def _receipt(self, experiment: Any, request: WorkflowExperimentDraftRequest,
                       evidence: WorkflowDraftEvidenceReceipt, gate: WorkflowGateReceipt,
                       review: WorkflowHumanReviewReceipt) -> WorkflowExperimentDraftReceipt:
        from sqlalchemy import select
        from agent.domain.intelligence_models import Variant

        expected = self._metadata(request, evidence, gate, review)
        if (getattr(experiment, "tenant_id", None) != request.tenant_id
                or getattr(experiment, "env", None) != request.env
                or getattr(experiment, "candidate_id", None) != request.candidate_id
                or getattr(experiment, "mode", None) != "simulation"
                or getattr(experiment, "status", None) != "draft"
                or dict(getattr(experiment, "traffic_policy", {}) or {}) != expected):
            raise WorkflowExperimentDraftSubmissionError(
                "workflow draft idempotency conflicts with authority metadata")
        variants = list((await self.session.scalars(select(Variant).where(
            Variant.experiment_id == experiment.id))).all())
        by_key = {row.key: row for row in variants}
        if (set(by_key) != {"control", "candidate"}
                or by_key["control"].is_control is not True
                or by_key["candidate"].candidate_id != request.candidate_id
                or any((row.payload or {}).get("serving_enabled") is not False
                       or (row.payload or {}).get("shadow_only") is not True
                       for row in by_key.values())):
            raise WorkflowExperimentDraftSubmissionError(
                "workflow draft idempotency conflicts with authority metadata")
        return WorkflowExperimentDraftReceipt(
            experiment_id=experiment.id, status="draft",
            request_fingerprint=expected["workflow_draft_submission"]["request_fingerprint"],
            tenant_id=request.tenant_id, env=request.env,
            workflow_id=request.workflow_id, workflow_version=request.workflow_version,
            candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
            proposal_id=request.proposal.proposal_id,
            proposal_fingerprint=request.proposal_fingerprint,
            evidence_id=evidence.evidence_id, gate_receipt_id=gate.gate_receipt_id,
            review_receipt_id=review.review_receipt_id,
            idempotency_key=request.idempotency_key, lineage_id=request.lineage_id)

    async def create_workflow_draft(
            self, request: WorkflowExperimentDraftRequest,
            evidence: WorkflowDraftEvidenceReceipt, gate: WorkflowGateReceipt,
            review: WorkflowHumanReviewReceipt) -> WorkflowExperimentDraftReceipt:
        # Lazy imports preserve the engine-only import boundary until a caller
        # explicitly selects the existing 3D persistence authority.
        from sqlalchemy import select
        from agent.domain.intelligence_models import Experiment
        from agent.intelligence.experiment.service import create_experiment

        name = self._name(request)
        existing = await self.session.scalar(select(Experiment).where(
            Experiment.tenant_id == request.tenant_id, Experiment.env == request.env,
            Experiment.name == name))
        if existing is not None:
            return await self._receipt(existing, request, evidence, gate, review)
        experiment = await create_experiment(
            self.session, tenant_id=request.tenant_id, name=name,
            domain=self.domain, env=request.env, unit_type=self.unit_type,
            playbook_id=request.workflow_id, candidate_id=request.candidate_id,
            mode="simulation", metrics=(),
            traffic_policy=self._metadata(request, evidence, gate, review),
            variants=(
                {"key": "control", "is_control": True, "allocation": 0.5,
                 "payload": {"serving_enabled": False, "shadow_only": True}},
                {"key": "candidate", "candidate_id": request.candidate_id,
                 "allocation": 0.5,
                 "payload": {"serving_enabled": False, "shadow_only": True,
                             "workflow_version": request.workflow_version}},
            ), created_by=self.created_by)
        return await self._receipt(experiment, request, evidence, gate, review)


@dataclass(frozen=True)
class WorkflowOptimizationDraftResult:
    """A canonical gate outcome and, only when green, its 3D draft receipt."""

    job: OptimizationJob
    gate_report: ChangeGateReport
    draft_receipt: WorkflowExperimentDraftReceipt | None


class WorkflowOptimizationDraftService:
    """Canonical local chain: candidate → full eval gate → review → 3D draft.

    This is the only high-level entry point for a workflow optimization draft.
    A caller supplies replayable evidence and a typed human-review receipt, but
    never a gate receipt: this service invokes the existing ``gate_change``
    over the real suite (which always includes held-out cases) and derives the
    internal gate binding from its resulting ``ChangeGateReport``.  A green
    candidate is evaluated/ranked/closed but intentionally never
    ``mark_applied``.

    ``persist_job`` commits the OptimizationJob before the existing 3D service
    creates its draft.  That repository API is the current authority contract,
    so a process fault between the two commits leaves a closed, unapplied
    candidate without an Experiment; retry is safe and this cross-resource
    atomicity gap remains explicitly PARTIAL.
    """

    def __init__(self, session: Any, *, suite: EvalSuite, decider: Any,
                 evaluation_authority: str, evaluation_authority_version: str,
                 authority: WorkflowExperimentDraftAuthority | Any | None = None,
                 allowed_review_roles: set[str] | frozenset[str] = _SAFE_REVIEW_ROLES,
                 clock: Any = lambda: datetime.now(timezone.utc),
                 review_max_age: Real = 24 * 60 * 60) -> None:
        if type(suite) is not EvalSuite or not callable(decider):
            raise WorkflowExperimentDraftSubmissionError(
                "workflow optimization evaluation inputs are invalid")
        self.evaluation_authority = _safe_text(
            evaluation_authority, "evaluation_authority")
        self.evaluation_authority_version = _safe_text(
            evaluation_authority_version, "evaluation_authority_version")
        self.session = session
        self.suite = suite
        self.decider = decider
        self.suite_fingerprint = self._suite_fingerprint(suite)
        self.draft_adapter = WorkflowExperimentDraftAdapter(
            authority if authority is not None
            else ExperimentServiceWorkflowDraftAuthority(session),
            allowed_review_roles=allowed_review_roles, clock=clock,
            review_max_age=review_max_age)

    @staticmethod
    def _job_id(request: WorkflowExperimentDraftRequest) -> str:
        material = f"{request.tenant_id}:{request.env}:{request.idempotency_key}"
        return "workflow-opt-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:48]

    @staticmethod
    def _preflight_fingerprint(request: WorkflowExperimentDraftRequest,
                               evidence: WorkflowDraftEvidenceReceipt,
                               review: WorkflowHumanReviewReceipt, *,
                               evaluation_authority: str,
                               evaluation_authority_version: str,
                               suite_fingerprint: str, reward: float) -> str:
        material = {"request": request.binding(), "evidence": asdict(evidence),
                    "review": asdict(review), "evaluation": {
                        "authority": evaluation_authority,
                        "version": evaluation_authority_version,
                        "suite_fingerprint": suite_fingerprint,
                        "reward": reward,
                    }}
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return "workflow-preflight-v1:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _suite_fingerprint(suite: EvalSuite) -> str:
        """Fingerprint every final-gate input, including held-out selection."""
        from agent.engine.eval.held_out import split_cases

        _, held_out = split_cases(suite.cases, suite.held_out_ratio, "")
        held_out_ids = frozenset(case.id for case in held_out)
        material = {
            "suite_id": suite.id, "baseline_score": suite.baseline_score,
            "gate_threshold": suite.gate_threshold,
            "variance_ceiling": suite.variance_ceiling,
            "held_out_ratio": suite.held_out_ratio, "held_out_salt": "",
            "cases": [{
                "id": case.id, "domain": case.domain,
                "snapshot": asdict(case.input_snapshot),
                "assertions": [expr.source for expr in case.assertions],
                "scoring": case.scoring, "tags": list(case.tags),
                "n_repeats": case.n_repeats,
                "held_out": case.id in held_out_ids,
            } for case in suite.cases],
        }
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
        return "workflow-suite-v1:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _internal_gate(request: WorkflowExperimentDraftRequest,
                       evidence: WorkflowDraftEvidenceReceipt,
                       report: ChangeGateReport) -> WorkflowGateReceipt:
        if report.approved is not True or report.eval_report is None:
            raise WorkflowExperimentDraftSubmissionError("workflow canonical gate is invalid")
        material = {
            "request": request.binding(), "evidence_id": evidence.evidence_id,
            "reason": report.reason,
            "suite_id": report.eval_report.suite_id,
            "pass_rate": report.eval_report.pass_rate,
            "held_out_count": report.eval_report.held_out_count,
            "descriptor": {"type": report.descriptor.change_type.value,
                           "level": report.descriptor.rsi_level.value,
                           "target": report.descriptor.target},
        }
        encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return WorkflowGateReceipt(
            gate_receipt_id="workflow-gate-v1:" + hashlib.sha256(
                encoded.encode("utf-8")).hexdigest(), approved=True,
            tenant_id=request.tenant_id, env=request.env,
            workflow_id=request.workflow_id, workflow_version=request.workflow_version,
            candidate_id=request.candidate_id, evaluation_id=request.evaluation_id,
            evidence_id=evidence.evidence_id, idempotency_key=request.idempotency_key,
            lineage_id=request.lineage_id, proposal_id=request.proposal.proposal_id,
            proposal_fingerprint=request.proposal_fingerprint)

    async def _assert_replay_compatible(self, *, job_id: str,
                                        request: WorkflowExperimentDraftRequest,
                                        preflight_fingerprint: str,
                                        objective_description: str) -> None:
        # Import persistence only at the real application-service boundary.
        from sqlalchemy import select
        from agent.domain.optimization_models import (OptimizationCandidateRecord,
                                                    OptimizationJobRecord)

        existing = await self.session.get(OptimizationJobRecord, job_id)
        if existing is None:
            return
        candidate = await self.session.scalar(select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id == job_id,
            OptimizationCandidateRecord.candidate_key == request.candidate_id))
        if (candidate is None or existing.tenant_id != request.tenant_id
                or existing.kind != "l_c_workflow_draft"
                or existing.status != "closed"
                or existing.objective_metric != "eval_pass_rate"
                or existing.objective_direction != "maximize"
                or existing.objective_description != objective_description
                or candidate.change_type != ChangeType.PLAYBOOK.value
                or candidate.rsi_level != SelfImproveLevel.L_C.value
                or candidate.target != request.workflow_id
                or candidate.status not in {"evaluated", "failed"}
                or (candidate.payload or {}).get("workflow_preflight_fingerprint")
                != preflight_fingerprint):
            raise WorkflowExperimentDraftSubmissionError(
                "workflow idempotency key conflicts with persisted candidate")

    async def submit(self, request: WorkflowExperimentDraftRequest, *, evidence: Any,
                     review: Any, reward: float = 0.0) -> WorkflowOptimizationDraftResult:
        if not isinstance(request, WorkflowExperimentDraftRequest):
            raise WorkflowExperimentDraftSubmissionError("workflow draft request is invalid")
        # All caller-originated authorities are checked before the job or an
        # Experiment can be written.  The canonical gate is intentionally
        # constructed below and cannot be passed in by a caller.
        valid_evidence = self.draft_adapter._validate_evidence(evidence, request)
        valid_review = self.draft_adapter._validate_review(
            review, request, valid_evidence, now=self.draft_adapter.clock(),
            review_max_age=self.draft_adapter.review_max_age,
            allowed_roles=self.draft_adapter.allowed_review_roles)
        if isinstance(reward, bool) or not isinstance(reward, Real) or not isfinite(float(reward)):
            raise WorkflowExperimentDraftSubmissionError("workflow optimization reward is invalid")
        preflight = self._preflight_fingerprint(
            request, valid_evidence, valid_review,
            evaluation_authority=self.evaluation_authority,
            evaluation_authority_version=self.evaluation_authority_version,
            suite_fingerprint=self.suite_fingerprint, reward=float(reward))
        job_id = self._job_id(request)
        objective_description = (request.proposal.rationale
                                 or request.proposal.change.diff.summary())
        await self._assert_replay_compatible(job_id=job_id, request=request,
                                             preflight_fingerprint=preflight,
                                             objective_description=objective_description)

        space = SearchSpace(choices={"workflow_version": (str(request.workflow_version),)})
        descriptor = ChangeDescriptor(
            change_type=ChangeType.PLAYBOOK, rsi_level=SelfImproveLevel.L_C,
            target=request.workflow_id,
            description=objective_description)
        candidate = OptimizationCandidate(
            candidate_id=request.candidate_id, descriptor=descriptor,
            search_space=space, params={"workflow_version": str(request.workflow_version)},
            payload={
                "workflow_preflight_fingerprint": preflight,
                "proposal_id": request.proposal.proposal_id,
                "proposal_fingerprint": request.proposal_fingerprint,
                "evaluation_id": request.evaluation_id,
                "evidence_id": valid_evidence.evidence_id,
                "evaluation_authority": self.evaluation_authority,
                "evaluation_authority_version": self.evaluation_authority_version,
                "evaluation_suite_fingerprint": self.suite_fingerprint,
                "reward": float(reward),
            })
        job = OptimizationJob(
            job_id=job_id, kind="l_c_workflow_draft",
            objective=OptimizationObjective(metric="eval_pass_rate", direction="maximize",
                                            description=descriptor.description),
            search_space=space)
        job.start_search()
        job.add_candidate(candidate)
        report = await gate_change(descriptor, self.suite, self.decider,
                                   human_approved=True)
        if report.approved is not True:
            job.record_failure(candidate.candidate_id, report.reason)
            job.mark_evaluated()
            job.close()
            await self._persist(job, request.tenant_id)
            return WorkflowOptimizationDraftResult(job=job, gate_report=report,
                                                    draft_receipt=None)
        if report.eval_report is None or report.eval_report.pass_rate is None:
            raise WorkflowExperimentDraftSubmissionError("workflow canonical gate is invalid")
        job.record_evaluation(candidate.candidate_id, CandidateEvaluation(
            score=report.eval_report.pass_rate, reward=float(reward)))
        job.mark_evaluated()
        job.rank()
        job.close()  # Deliberately no mark_applied: a draft is not an apply.
        await self._persist(job, request.tenant_id)
        gate = self._internal_gate(request, valid_evidence, report)
        receipt = await self.draft_adapter.submit(
            request, evidence=valid_evidence, gate=gate, review=valid_review)
        # create_experiment flushes.  Make the successful second authority
        # visible to a fresh service/session for deterministic replay.
        await self.session.commit()
        return WorkflowOptimizationDraftResult(job=job, gate_report=report,
                                                draft_receipt=receipt)

    async def _persist(self, job: OptimizationJob, tenant_id: str) -> None:
        from agent.governance.optimization_repo import persist_job
        await persist_job(self.session, job, tenant_id=tenant_id)


__all__ = [
    "WorkflowDraftEvidenceReceipt", "WorkflowExperimentDraftAdapter",
    "WorkflowExperimentDraftAuthority", "WorkflowExperimentDraftReceipt",
    "WorkflowExperimentDraftRequest", "WorkflowExperimentDraftSubmissionError",
    "WorkflowGateReceipt", "WorkflowHumanReviewReceipt",
    "ExperimentServiceWorkflowDraftAuthority",
    "WorkflowOptimizationDraftResult", "WorkflowOptimizationDraftService",
]
