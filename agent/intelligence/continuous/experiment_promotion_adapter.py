"""Read-only 3D Experiment authority adapter for controlled 3G3 promotion.

The adapter does not promote, roll back, schedule, or mutate an experiment.
It turns the persisted 3D Experiment/Variant/result facts into a strict,
secret-free eligibility receipt.  The receipt's revision is a digest of the
authority-owned state, so a 3G request cannot reuse evidence after a result,
scope, candidate arm, or status changes.

Approval and rollback remain separate 3G3 authorities: an Experiment result
is evidence of eligibility, never authorization to deploy.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from agent.governance import experiment_repo

from .promotion import PromotionRequest


class ExperimentPromotionAuthorityError(ValueError):
    """The persisted Experiment cannot furnish a promotion eligibility fact."""


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ExperimentPromotionAuthorityError(f"{name} is required")
    return value.strip()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      default=str).encode("utf-8")


def _revision(*, experiment: Any, candidate_version: str) -> str:
    """Stable state revision; 3D has no mutable caller-provided version field."""
    material = {
        "experiment_id": experiment.id,
        "tenant_id": experiment.tenant_id,
        "env": experiment.env,
        "candidate_id": experiment.candidate_id,
        "candidate_version": candidate_version,
        "status": experiment.status,
        "result": experiment.result,
        "updated_at": str(experiment.updated_at),
    }
    return "3d:" + hashlib.sha256(_canonical(material)).hexdigest()


@dataclass(frozen=True)
class ExperimentPromotionReceipt:
    """One complete, read-only statement of Experiment promotion eligibility."""

    experiment_id: str
    experiment_version: str
    tenant_id: str
    env: str
    candidate_id: str
    candidate_version: str
    passed: bool
    issued_at: datetime

    def __post_init__(self) -> None:
        for value, name in (
            (self.experiment_id, "experiment_id"),
            (self.experiment_version, "experiment_version"),
            (self.tenant_id, "tenant_id"), (self.candidate_id, "candidate_id"),
            (self.candidate_version, "candidate_version"),
        ):
            _required(value, name)
        if self.env not in {"sim", "prod"}:
            raise ExperimentPromotionAuthorityError("env is unsupported")
        if not isinstance(self.passed, bool):
            raise ExperimentPromotionAuthorityError("passed must be boolean")
        if (not isinstance(self.issued_at, datetime) or self.issued_at.tzinfo is None
                or self.issued_at.utcoffset() is None):
            raise ExperimentPromotionAuthorityError("issued_at must be aware")

    def as_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "experiment_version": self.experiment_version,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "candidate_id": self.candidate_id,
            "candidate_version": self.candidate_version,
            "passed": self.passed,
            "issued_at": self.issued_at.isoformat(),
        }


class ExperimentPromotionAuthority:
    """Injectable checker backed by the existing 3D Experiment repository.

    It only issues a positive receipt for a completed Experiment whose
    authority-owned result is promotion eligible in the same environment.
    Candidate version is read from the selected Variant payload, so an
    experiment candidate arm cannot be replayed for a different candidate
    version.  Calls are read-only and do not cache results.
    """

    def __init__(self, session: AsyncSession) -> None:
        if not isinstance(session, AsyncSession):
            raise ExperimentPromotionAuthorityError("AsyncSession is required")
        self._session = session

    async def issue_receipt(self, *, experiment_id: str, tenant_id: str,
                            env: str, candidate_id: str,
                            candidate_version: str) -> ExperimentPromotionReceipt:
        experiment_id = _required(experiment_id, "experiment_id")
        tenant_id = _required(tenant_id, "tenant_id")
        candidate_id = _required(candidate_id, "candidate_id")
        candidate_version = _required(candidate_version, "candidate_version")
        if env not in {"sim", "prod"}:
            raise ExperimentPromotionAuthorityError("env is unsupported")
        experiment = await experiment_repo.get_experiment(
            self._session, experiment_id, tenant_id=tenant_id)
        if experiment is None:
            raise ExperimentPromotionAuthorityError("experiment is unavailable")
        if (experiment.tenant_id != tenant_id or experiment.env != env
                or experiment.candidate_id != candidate_id):
            raise ExperimentPromotionAuthorityError("experiment scope mismatch")
        variants = await experiment_repo.get_variants(self._session, experiment_id)
        matched = [variant for variant in variants
                   if variant.candidate_id == candidate_id
                   and isinstance(variant.payload, Mapping)
                   and variant.payload.get("candidate_version") == candidate_version]
        if len(matched) != 1:
            raise ExperimentPromotionAuthorityError("candidate version is not an experiment arm")
        result = experiment.result if isinstance(experiment.result, Mapping) else {}
        common = (
            experiment.status == "completed"
            and result.get("sample_env") == env
            and result.get("verdict") == "passed"
        )
        if env == "prod":
            # ``None`` is accepted only for pre-sim-evidence legacy prod
            # records.  New authority writes always bind this explicitly.
            passed = (common and result.get("promotion_evidence_env") in {None, "prod"}
                      and result.get("promotion_eligible") is True
                      and result.get("sim_promotion_eligible") is not True)
        else:
            passed = (common and result.get("promotion_evidence_env") == "sim"
                      and result.get("sim_promotion_eligible") is True
                      and result.get("promotion_eligible") is False)
        issued_at = experiment.updated_at
        if issued_at.tzinfo is None:
            issued_at = issued_at.replace(tzinfo=timezone.utc)
        return ExperimentPromotionReceipt(
            experiment_id=experiment.id,
            experiment_version=_revision(
                experiment=experiment, candidate_version=candidate_version),
            tenant_id=experiment.tenant_id, env=experiment.env,
            candidate_id=candidate_id, candidate_version=candidate_version,
            passed=passed, issued_at=issued_at,
        )

    async def __call__(self, request: PromotionRequest) -> bool:
        """Return the bool port expected by ``ControlledPromotionService``."""
        if not isinstance(request, PromotionRequest):
            return False
        try:
            receipt = await self.issue_receipt(
                experiment_id=request.experiment_id, tenant_id=request.tenant_id,
                env=request.env, candidate_id=request.candidate_id,
                candidate_version=request.candidate_version)
            return receipt.passed and receipt.experiment_version == request.experiment_version
        except Exception:
            return False


__all__ = [
    "ExperimentPromotionAuthority", "ExperimentPromotionAuthorityError",
    "ExperimentPromotionReceipt",
]
