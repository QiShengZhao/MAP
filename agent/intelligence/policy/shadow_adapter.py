"""Narrow 3F -> 3D shadow submission boundary.

This module deliberately submits *descriptions* to the existing Experiment
Service.  It neither starts a runner nor records a decision as traffic, and a
successful submission is not a successful shadow observation.  Consequently
the value returned to :class:`PolicyPipeline` always remains fail-closed until
the 3D execution authority has produced observation evidence.

The 3D experiment schema predates policy-specific idempotency/version/suite
fields.  ``ExperimentServiceShadowAuthority`` preserves those fields in the
authority-owned experiment's ``traffic_policy.shadow_submission`` envelope;
it does not introduce a second experiment table or a local shadow ledger.
"""
from __future__ import annotations

import hashlib
import inspect
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from math import isfinite
from numbers import Real
from typing import Any, Callable, Mapping, Protocol


_SAFE_PROD_REVIEWER_ROLES = frozenset({"platform_admin", "tenant_admin"})
_MAX_REVIEW_FUTURE_SKEW = timedelta(minutes=5)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)

class ShadowSubmissionError(ValueError):
    """A stable, non-sensitive policy-to-experiment boundary error."""


class ExperimentShadowAuthority(Protocol):
    """The only write boundary accepted by :class:`PolicyShadowAdapter`."""

    def submit_shadow(self, request: "ShadowExperimentRequest") -> Any: ...


class ProdShadowReviewAuthority(Protocol):
    """External/manual approval boundary required before a prod submission."""

    def approve_shadow(self, request: "ShadowExperimentRequest") -> Any: ...


@dataclass(frozen=True)
class ShadowExperimentRequest:
    tenant_id: str
    env: str
    candidate_id: str
    policy_version: str
    idempotency_key: str
    suite_id: str
    suite_key: str
    lineage_id: str
    replay_fingerprint: str
    mode: str
    approval_ref: str = ""
    approver_id: str = ""
    approver_role: str = ""
    reviewed_at: str = ""

    def __post_init__(self) -> None:
        for name in ("tenant_id", "candidate_id", "policy_version", "idempotency_key",
                     "suite_id", "suite_key", "lineage_id", "replay_fingerprint"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ShadowSubmissionError("shadow submission identity is incomplete")
        if self.env not in {"sim", "prod"}:
            raise ShadowSubmissionError("shadow submission environment is invalid")
        if self.mode not in {"simulation", "shadow"}:
            raise ShadowSubmissionError("shadow submission mode is invalid")
        if self.env == "prod" and self.mode != "shadow":
            raise ShadowSubmissionError("prod submissions must use shadow mode")
        approval = (self.approval_ref, self.approver_id, self.approver_role,
                    self.reviewed_at)
        if any(approval) and not all(isinstance(value, str) and value.strip()
                                     for value in approval):
            raise ShadowSubmissionError("shadow approval audit is incomplete")

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class ExperimentAuthorityReceipt:
    """Receipt shape that is safe to accept from a 3D authority."""

    experiment_id: str
    tenant_id: str
    env: str
    candidate_id: str
    policy_version: str
    idempotency_key: str
    suite_id: str
    suite_key: str
    lineage_id: str
    replay_fingerprint: str
    mode: str
    approval_ref: str = ""
    approver_id: str = ""
    approver_role: str = ""
    reviewed_at: str = ""
    status: str = "draft"

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def _receipt(value: Any) -> ExperimentAuthorityReceipt:
    if isinstance(value, ExperimentAuthorityReceipt):
        return value
    if isinstance(value, Mapping):
        fields = frozenset(ExperimentAuthorityReceipt.__dataclass_fields__)
        if frozenset(value) != fields:
            raise ShadowSubmissionError("shadow authority receipt is incomplete")
        try:
            return ExperimentAuthorityReceipt(**dict(value))
        except (KeyError, TypeError, ValueError) as exc:
            raise ShadowSubmissionError("shadow authority receipt is incomplete") from exc
    raise ShadowSubmissionError("shadow authority receipt is invalid")


def _validate_receipt(receipt: ExperimentAuthorityReceipt,
                      request: ShadowExperimentRequest) -> None:
    for name in ("experiment_id", "tenant_id", "env", "candidate_id", "policy_version",
                 "idempotency_key", "suite_id", "suite_key", "lineage_id",
                 "replay_fingerprint", "mode"):
        value = getattr(receipt, name)
        if not isinstance(value, str) or not value.strip():
            raise ShadowSubmissionError("shadow authority receipt is incomplete")
    for name in ("tenant_id", "env", "candidate_id", "policy_version", "idempotency_key",
                 "suite_id", "suite_key", "lineage_id", "replay_fingerprint", "mode"):
        if getattr(receipt, name) != getattr(request, name):
            raise ShadowSubmissionError("shadow authority receipt scope mismatch")
    if receipt.status != "draft":
        raise ShadowSubmissionError("shadow authority receipt status is invalid")
    for name in ("approval_ref", "approver_id", "approver_role", "reviewed_at"):
        if getattr(receipt, name) != getattr(request, name):
            raise ShadowSubmissionError("shadow authority receipt scope mismatch")


@dataclass(frozen=True)
class ProdShadowReviewReceipt:
    """Secret-free, human-review receipt required for a prod shadow draft."""

    approved: bool
    tenant_id: str
    env: str
    candidate_id: str
    policy_version: str
    idempotency_key: str
    suite_id: str
    suite_key: str
    lineage_id: str
    replay_fingerprint: str
    mode: str
    approval_ref: str
    approver_id: str
    approver_role: str
    reviewed_at: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _review_receipt(value: Any, request: ShadowExperimentRequest,
                    allowed_roles: frozenset[str], *, now: datetime,
                    review_max_age: timedelta) -> ProdShadowReviewReceipt:
    fields = frozenset(ProdShadowReviewReceipt.__dataclass_fields__)
    if isinstance(value, Mapping):
        if frozenset(value) != fields:
            raise ShadowSubmissionError("prod shadow review receipt is incomplete")
        try:
            review = ProdShadowReviewReceipt(**dict(value))
        except (TypeError, ValueError) as exc:
            raise ShadowSubmissionError("prod shadow review receipt is invalid") from exc
    elif isinstance(value, ProdShadowReviewReceipt):
        review = value
    else:
        raise ShadowSubmissionError("prod shadow review receipt is invalid")
    if review.approved is not True:
        raise ShadowSubmissionError("prod shadow review was not approved")
    for name in ("tenant_id", "env", "candidate_id", "policy_version", "idempotency_key",
                 "suite_id", "suite_key", "lineage_id", "replay_fingerprint", "mode"):
        if getattr(review, name) != getattr(request, name):
            raise ShadowSubmissionError("prod shadow review scope mismatch")
    if review.approver_role not in allowed_roles:
        raise ShadowSubmissionError("prod shadow review role is not allowed")
    for name in ("approval_ref", "approver_id", "reviewed_at"):
        if not isinstance(getattr(review, name), str) or not getattr(review, name).strip():
            raise ShadowSubmissionError("prod shadow review audit is incomplete")
    try:
        reviewed_at = datetime.fromisoformat(review.reviewed_at.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ShadowSubmissionError("prod shadow review time is invalid") from exc
    if reviewed_at.tzinfo is None or reviewed_at.utcoffset() is None:
        raise ShadowSubmissionError("prod shadow review time is invalid")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ShadowSubmissionError("prod shadow review clock is invalid")
    if reviewed_at > now + _MAX_REVIEW_FUTURE_SKEW or now - reviewed_at > review_max_age:
        raise ShadowSubmissionError("prod shadow review time is outside acceptance window")
    return review


async def _call(boundary: Any, method: str,
                request: ShadowExperimentRequest) -> Any:
    fn = getattr(boundary, method, boundary)
    if not callable(fn):
        raise ShadowSubmissionError("shadow authority is unavailable")
    # Select the supported dependency-injection shape before invocation.  Do
    # not retry after a TypeError: an authority may have already mutated state
    # before raising and a second call would violate the submission boundary.
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    keyword_only = ("request" in parameters and
                    parameters["request"].kind.name == "KEYWORD_ONLY")
    result = fn(request=request) if keyword_only else fn(request)
    if inspect.isawaitable(result):
        return await result
    return result


class PolicyShadowAdapter:
    """Pipeline ``ShadowAdapter`` that submits a 3D draft, never traffic.

    ``mode`` is deliberately limited to the existing Experiment Service's
    non-serving modes.  Production submissions additionally require a review
    authority because the current 3D contract has no automatic-prod approval
    field.  Missing authority, review, or a malformed receipt returns a stable
    failed result; it never fabricates ``passed=True``.
    """

    def __init__(self, authority: ExperimentShadowAuthority | Any | None, *,
                 suite_id: str = "policy_pipeline", suite_key: str = "policy_pipeline",
                 mode: str = "simulation",
                 prod_review_authority: ProdShadowReviewAuthority | Any | None = None,
                 allowed_prod_reviewer_roles: set[str] | frozenset[str] =
                 _SAFE_PROD_REVIEWER_ROLES,
                 clock: Callable[[], datetime] = _utc_now,
                 review_max_age: Real = 24 * 60 * 60) -> None:
        if mode not in {"simulation", "shadow"}:
            raise ShadowSubmissionError("shadow submission mode is invalid")
        if not isinstance(suite_id, str) or not suite_id.strip() or \
                not isinstance(suite_key, str) or not suite_key.strip():
            raise ShadowSubmissionError("shadow suite identity is required")
        self.authority = authority
        self.suite_id = suite_id.strip()
        self.suite_key = suite_key.strip()
        self.mode = mode
        self.prod_review_authority = prod_review_authority
        if not isinstance(allowed_prod_reviewer_roles, (set, frozenset)):
            raise ShadowSubmissionError("prod reviewer roles are invalid")
        roles = frozenset(allowed_prod_reviewer_roles)
        if not roles or not roles <= _SAFE_PROD_REVIEWER_ROLES:
            raise ShadowSubmissionError("prod reviewer roles are invalid")
        self.allowed_prod_reviewer_roles = roles
        if not callable(clock):
            raise ShadowSubmissionError("prod shadow review clock is invalid")
        self.clock = clock
        if isinstance(review_max_age, bool) or not isinstance(review_max_age, Real) or \
                not isfinite(float(review_max_age)) or float(review_max_age) <= 0:
            raise ShadowSubmissionError("prod shadow review max age is invalid")
        self.review_max_age = timedelta(seconds=float(review_max_age))

    def _request(self, candidate: Any, report: Any) -> ShadowExperimentRequest:
        payload = getattr(candidate, "payload", None)
        params = getattr(candidate, "params", None)
        candidate_id = getattr(candidate, "candidate_id", None)
        if not isinstance(payload, Mapping) or not isinstance(params, Mapping) or \
                not isinstance(candidate_id, str) or not candidate_id.strip():
            raise ShadowSubmissionError("policy candidate is invalid")
        tenant_id = getattr(report, "tenant_id", None)
        env = getattr(report, "env", None)
        key = getattr(report, "idempotency_key", None)
        lineage = getattr(report, "lineage", None)
        if payload.get("tenant_id") != tenant_id or payload.get("env") != env or \
                not isinstance(lineage, Mapping):
            raise ShadowSubmissionError("policy candidate scope mismatch")
        version = str(payload.get("policy_version", "")).strip()
        if not version or str(params.get("policy_version", "")).strip() != version:
            raise ShadowSubmissionError("policy candidate version mismatch")
        lineage_id = lineage.get("lineage_id")
        fingerprint = lineage.get("replay_fingerprint")
        if not isinstance(lineage_id, str) or not isinstance(fingerprint, str):
            raise ShadowSubmissionError("policy lineage is incomplete")
        self._validate_ope(payload, tenant_id, env, candidate_id, version)
        return ShadowExperimentRequest(
            tenant_id=tenant_id, env=env, candidate_id=candidate_id,
            policy_version=version, idempotency_key=key,
            suite_id=self.suite_id, suite_key=self.suite_key,
            lineage_id=lineage_id, replay_fingerprint=fingerprint, mode=self.mode)

    def _validate_ope(self, payload: Mapping[str, Any], tenant_id: str, env: str,
                      candidate_id: str, version: str) -> None:
        ope = payload.get("evidence", {}).get("ope") \
            if isinstance(payload.get("evidence"), Mapping) else None
        if not isinstance(ope, Mapping) or not ope:
            raise ShadowSubmissionError("policy suite evidence is missing")
        for value in ope.values():
            metadata = value.get("metadata") if isinstance(value, Mapping) else None
            if not isinstance(metadata, Mapping) or any((
                    metadata.get("tenant_id") != tenant_id,
                    metadata.get("env") != env,
                    metadata.get("candidate_id") != candidate_id,
                    str(metadata.get("policy_version", "")) != version,
                    metadata.get("suite_id") != self.suite_id,
                    metadata.get("suite_key") != self.suite_key,
            )):
                raise ShadowSubmissionError("policy suite evidence scope mismatch")

    async def __call__(self, *, candidate: Any, events: tuple[Any, ...], report: Any) -> dict[str, Any]:
        del events  # A submission is deliberately independent of traffic execution.
        try:
            request = self._request(candidate, report)
        except ShadowSubmissionError:
            return {"passed": False, "submitted": False,
                    "reason": "shadow_contract_invalid"}
        if self.authority is None:
            return {"passed": False, "submitted": False,
                    "reason": "shadow_authority_missing"}
        if request.env == "prod":
            if self.prod_review_authority is None:
                return {"passed": False, "submitted": False,
                        "reason": "prod_shadow_requires_human_review"}
            try:
                review = _review_receipt(
                    await _call(self.prod_review_authority, "approve_shadow", request),
                    request, self.allowed_prod_reviewer_roles,
                    now=self.clock(), review_max_age=self.review_max_age)
                request = replace(request, approval_ref=review.approval_ref,
                                  approver_id=review.approver_id,
                                  approver_role=review.approver_role,
                                  reviewed_at=review.reviewed_at)
            except Exception:
                return {"passed": False, "submitted": False,
                        "reason": "prod_shadow_review_rejected"}
        try:
            receipt = _receipt(await _call(self.authority, "submit_shadow", request))
            _validate_receipt(receipt, request)
        except ShadowSubmissionError:
            return {"passed": False, "submitted": False,
                    "reason": "shadow_authority_receipt_invalid"}
        except Exception:
            return {"passed": False, "submitted": False,
                    "reason": "shadow_authority_unavailable"}
        # Draft creation/receipt is evidence of submission only.  It cannot be
        # promoted to a passing observation without 3D execution facts.
        return {"passed": False, "submitted": True,
                "reason": "shadow_submitted_pending_observation",
                "receipt": receipt.as_dict()}


class ExperimentServiceShadowAuthority:
    """Translate a validated policy request into the existing 3D authority.

    This small integration layer makes a deterministic Experiment name the
    durable idempotency slot because 3D's current schema has no separate
    idempotency column.  Any same-key metadata mutation is checked before a
    new row is added and is rejected rather than overwritten.
    """

    def __init__(self, session: Any, *, domain: str = "policy",
                 unit_type: str = "tenant_playbook", playbook_id: str = "policy-pipeline",
                 metrics: tuple[str, ...] = (), created_by: str = "policy-shadow-adapter") -> None:
        self.session = session
        self.domain = domain
        self.unit_type = unit_type
        self.playbook_id = playbook_id
        self.metrics = tuple(metrics)
        self.created_by = created_by

    @staticmethod
    def _name(request: ShadowExperimentRequest) -> str:
        digest = hashlib.sha256(
            f"{request.tenant_id}:{request.env}:{request.idempotency_key}".encode()).hexdigest()
        return f"policy-shadow-{digest[:40]}"

    @staticmethod
    def _metadata(request: ShadowExperimentRequest) -> dict[str, Any]:
        return {"shadow_only": True, "serving_enabled": False,
                "shadow_submission": request.as_dict()}

    def _receipt(self, experiment: Any, request: ShadowExperimentRequest) -> ExperimentAuthorityReceipt:
        metadata = (getattr(experiment, "traffic_policy", {}) or {}).get("shadow_submission")
        if not isinstance(metadata, Mapping) or dict(metadata) != request.as_dict() or \
                experiment.tenant_id != request.tenant_id or experiment.env != request.env or \
                experiment.candidate_id != request.candidate_id or experiment.mode != request.mode or \
                experiment.status != "draft":
            raise ShadowSubmissionError("idempotency key conflicts with experiment metadata")
        return ExperimentAuthorityReceipt(experiment_id=experiment.id, status=experiment.status,
                                          **request.as_dict())

    async def submit_shadow(self, request: ShadowExperimentRequest) -> ExperimentAuthorityReceipt:
        # Keep the generic PolicyShadowAdapter importable in an engine-only
        # process.  The database-backed implementation is loaded only when a
        # caller explicitly chooses the existing 3D authority.
        from sqlalchemy import select
        from agent.domain.intelligence_models import Experiment
        from agent.intelligence.experiment.service import create_experiment

        name = self._name(request)
        existing = await self.session.scalar(select(Experiment).where(
            Experiment.tenant_id == request.tenant_id, Experiment.env == request.env,
            Experiment.name == name))
        if existing is not None:
            return self._receipt(existing, request)
        metadata = self._metadata(request)
        experiment = await create_experiment(
            self.session, tenant_id=request.tenant_id, name=name, domain=self.domain,
            env=request.env, unit_type=self.unit_type, playbook_id=self.playbook_id,
            candidate_id=request.candidate_id, mode=request.mode, metrics=self.metrics,
            traffic_policy=metadata,
            variants=(
                {"key": "control", "is_control": True, "allocation": 0.5,
                 "payload": {"serving_enabled": False, "shadow_only": True}},
                {"key": "candidate", "candidate_id": request.candidate_id, "allocation": 0.5,
                 "payload": {"serving_enabled": False, "shadow_only": True,
                             "policy_version": request.policy_version}},
            ), created_by=self.created_by)
        return self._receipt(experiment, request)


__all__ = [
    "ExperimentAuthorityReceipt", "ExperimentServiceShadowAuthority",
    "ExperimentShadowAuthority", "PolicyShadowAdapter", "ProdShadowReviewAuthority",
    "ShadowExperimentRequest", "ShadowSubmissionError",
]
