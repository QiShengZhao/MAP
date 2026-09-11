"""Persist OPE reports through the existing EvalRegistry authority (3F0).

The EvalRegistry tables intentionally have no policy-specific schema.  This
adapter therefore keeps the existing repository as the only write authority
and stores OPE-specific fields in the evaluator config and result evidence.
No ORM or second repository is defined here.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.intelligence.policy.ope import OPEReport
from agent.domain.eval_models import (
    EvalRegistryCase,
    EvalRegistryEvaluator,
    EvalRegistryResult,
    EvalRegistryRun,
    EvalRegistrySuite,
)
from agent.governance import eval_registry_repo as registry_repo


class OPEEvalRegistryError(ValueError):
    """Stable, non-secret adapter failure."""


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in sorted(
            value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


_SENSITIVE_KEYS = (
    "token", "password", "secret", "credential", "authorization", "cookie",
)
_URL_USERINFO = re.compile(r"([a-z][a-z0-9+.-]*://)([^/@\s]+)(@)", re.IGNORECASE)


def _safe(value: Any) -> Any:
    """Recursively redact secret-like keys and URL userinfo before evidence."""
    value = _jsonable(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower().replace("-", "_")
            result[key] = "[REDACTED]" if any(marker in key_text for marker in _SENSITIVE_KEYS) else _safe(item)
        return result
    if isinstance(value, list):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return _URL_USERINFO.sub(r"\1[REDACTED]@", value)
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        _jsonable(value), sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OPEEvalRegistryError(f"{name} is required")
    return value.strip()


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OPEEvalRegistryError(f"{name} is invalid")
    value = float(value)
    if not math.isfinite(value):
        raise OPEEvalRegistryError(f"{name} is invalid")
    return value


def _variance(report: OPEReport) -> float:
    """Validate the producer variance before touching the registry."""
    diagnostics = report.diagnostics if isinstance(report.diagnostics, Mapping) else {}
    value = _finite(diagnostics.get("variance", 0.0), "variance")
    if value < 0:
        raise OPEEvalRegistryError("variance_invalid")
    return value


def _confidence_interval(report: OPEReport) -> tuple[tuple[float, float] | None, str]:
    """Use only a producer-supplied confidence interval.

    OPEReport currently has no variance field, so this adapter never invents
    precision from estimate/ESS.  Missing CI remains explicitly unavailable.
    """
    diagnostics = report.diagnostics if isinstance(report.diagnostics, Mapping) else {}
    raw = diagnostics.get("confidence_interval", diagnostics.get("ci"))
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        lower, upper = _finite(raw[0], "confidence interval lower"), _finite(raw[1], "confidence interval upper")
        if lower > upper:
            raise OPEEvalRegistryError("confidence interval is invalid")
        return (lower, upper), "producer"
    if "ci_lower" in diagnostics or "ci_upper" in diagnostics:
        if "ci_lower" not in diagnostics or "ci_upper" not in diagnostics:
            raise OPEEvalRegistryError("confidence interval is incomplete")
        lower, upper = _finite(diagnostics["ci_lower"], "confidence interval lower"), _finite(diagnostics["ci_upper"], "confidence interval upper")
        if lower > upper:
            raise OPEEvalRegistryError("confidence interval is invalid")
        return (lower, upper), "producer"
    return None, "unavailable"


@dataclass(frozen=True)
class OPERegistryWrite:
    evaluator: EvalRegistryEvaluator
    run: EvalRegistryRun
    result: EvalRegistryResult
    payload_fingerprint: str
    confidence_interval: tuple[float, float] | None
    lineage: Mapping[str, Any]
    idempotent: bool


class OPEEvalRegistryAdapter:
    """Bridge one valid OPEReport to existing EvalRegistry rows."""

    def __init__(self, *, evaluator_key: str = "policy_ope") -> None:
        self.evaluator_key = _required(evaluator_key, "evaluator_key")

    @staticmethod
    async def _load_scope(session: AsyncSession, *, report: OPEReport,
                          suite_id: str, case_id: str) -> tuple[EvalRegistrySuite, EvalRegistryCase]:
        suite = await session.scalar(select(EvalRegistrySuite).where(
            EvalRegistrySuite.id == suite_id,
            EvalRegistrySuite.tenant_id == report.tenant_id))
        case = await session.scalar(select(EvalRegistryCase).where(
            EvalRegistryCase.id == case_id,
            EvalRegistryCase.tenant_id == report.tenant_id))
        if suite is None or case is None:
            raise OPEEvalRegistryError("eval_registry_scope_not_found")
        if suite.suite_key != report.suite_key:
            raise OPEEvalRegistryError("eval_registry_suite_scope_conflict")
        refs = suite.case_refs if isinstance(suite.case_refs, list) else []
        if not any(isinstance(ref, Mapping)
                   and ref.get("case_key") == case.case_key
                   and ref.get("version") == case.version for ref in refs):
            raise OPEEvalRegistryError("eval_registry_case_not_in_suite")
        return suite, case

    @staticmethod
    def _validate(report: OPEReport, *, suite_id: str, case_id: str) -> tuple[dict[str, Any], tuple[tuple[float, float] | None, str]]:
        if not isinstance(report, OPEReport):
            raise OPEEvalRegistryError("report_type_invalid")
        if report.env not in {"sim", "prod"}:
            raise OPEEvalRegistryError("unsupported_env")
        _required(report.tenant_id, "tenant_id")
        _required(report.policy_version, "policy_version")
        _required(report.candidate_id, "candidate_id")
        _required(suite_id, "suite_id")
        _required(case_id, "case_id")
        if report.estimator not in {"ips", "snips"}:
            raise OPEEvalRegistryError("unsupported_estimator")
        if (isinstance(report.sample_count, bool) or
                not isinstance(report.sample_count, int) or report.sample_count < 1):
            raise OPEEvalRegistryError("sample_count_invalid")
        if (isinstance(report.support_count, bool) or
                not isinstance(report.support_count, int) or
                report.support_count < 1 or report.support_count > report.sample_count):
            raise OPEEvalRegistryError("no_policy_support")
        estimate = _finite(report.estimate, "estimate")
        effective = _finite(report.effective_sample_size, "effective_sample_size")
        weight_sum = _finite(report.weight_sum, "weight_sum")
        variance = _variance(report)
        if effective <= 0 or weight_sum <= 0:
            raise OPEEvalRegistryError("no_policy_support")
        confidence_interval, ci_method = _confidence_interval(report)
        payload = {
            "tenant_id": report.tenant_id, "env": report.env,
            "suite_key": report.suite_key, "suite_id": suite_id,
            "candidate_id": report.candidate_id,
            "policy_version": report.policy_version,
            "estimator": report.estimator,
            "estimate": estimate, "sample_count": report.sample_count,
            "support_count": report.support_count,
            "effective_sample_size": effective, "weight_sum": weight_sum,
            "variance": variance,
            "confidence_interval": list(confidence_interval) if confidence_interval else None,
            "confidence_interval_method": ci_method,
            "diagnostics": _safe(report.diagnostics),
        }
        return payload, (confidence_interval, ci_method)

    async def persist(self, session: AsyncSession, report: OPEReport, *,
                      suite_id: str | None = None, case_id: str | None = None) -> OPERegistryWrite:
        """Validate, idempotently persist, and read back an OPE report.

        ``suite_id`` and ``case_id`` are existing EvalRegistry authority IDs;
        this adapter never invents a parallel suite/case store.
        """
        suite_id = suite_id or report.suite_id
        case_id = case_id or ""
        payload, ci = self._validate(report, suite_id=suite_id or "", case_id=case_id)
        fingerprint = _digest(payload)
        run_identity = {
            "tenant_id": report.tenant_id,
            "env": report.env,
            "suite_id": suite_id,
            "case_id": case_id,
            "suite_key": report.suite_key,
            "policy_version": report.policy_version,
            "candidate_id": report.candidate_id,
            "estimator": report.estimator,
        }
        # The ORM column is String(128); retain the complete identity in
        # evidence while using a bounded, deterministic database key.
        run_key = "ope-v1-" + _digest(run_identity)
        config = {
            "kind": "policy_ope", "env": report.env,
            "policy_version": report.policy_version,
            "candidate_id": report.candidate_id,
            "suite_key": report.suite_key,
        }
        existing = await session.scalar(select(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == report.tenant_id,
            EvalRegistryRun.run_key == run_key))
        if existing is not None:
            existing_result = await session.scalar(select(EvalRegistryResult).where(
                EvalRegistryResult.run_id == existing.id,
                EvalRegistryResult.case_id == case_id,
                EvalRegistryResult.tenant_id == report.tenant_id))
            if existing_result is None:
                raise OPEEvalRegistryError("run_key_missing_result")
            previous = (existing_result.evidence or {}).get("payload_fingerprint")
            if previous != fingerprint:
                raise OPEEvalRegistryError("run_key_payload_conflict")
            if existing.suite_id != suite_id or existing.candidate_id != report.candidate_id:
                raise OPEEvalRegistryError("run_key_scope_conflict")
            evaluator_id = existing_result.evaluator_id
            evaluator = await session.scalar(select(EvalRegistryEvaluator).where(
                EvalRegistryEvaluator.id == evaluator_id,
                EvalRegistryEvaluator.tenant_id == report.tenant_id)) if evaluator_id else None
            if evaluator is None or _jsonable(evaluator.config) != _jsonable(config):
                raise OPEEvalRegistryError("evaluator_missing")
            suite, case = await self._load_scope(session, report=report,
                                                 suite_id=suite_id or "", case_id=case_id)
            if existing_result.run_id != existing.id or existing_result.case_id != case.id:
                raise OPEEvalRegistryError("run_key_scope_conflict")
            return OPERegistryWrite(evaluator=evaluator, run=existing,
                                    result=existing_result, payload_fingerprint=fingerprint,
                                    confidence_interval=ci[0],
                                    lineage=dict(existing_result.evidence.get("lineage", {})),
                                    idempotent=True)

        suite, case = await self._load_scope(session, report=report,
                                             suite_id=suite_id or "", case_id=case_id)
        evaluator_rows = (await session.scalars(select(EvalRegistryEvaluator).where(
            EvalRegistryEvaluator.tenant_id == report.tenant_id,
            EvalRegistryEvaluator.evaluator_key == self.evaluator_key,
            EvalRegistryEvaluator.status == "active"))).all()
        evaluator = next((row for row in evaluator_rows
                          if _jsonable(row.config) == _jsonable(config)), None)
        evidence = {
            "adapter": "policy_ope_eval_registry",
            "payload_fingerprint": fingerprint,
            "tenant_id": report.tenant_id, "env": report.env,
            "suite_key": suite.suite_key, "suite_version": suite.version,
            "candidate_id": report.candidate_id,
            "policy_version": report.policy_version,
            "estimator": report.estimator,
            "ips": report.estimate if report.estimator == "ips" else None,
            "snips": report.estimate if report.estimator == "snips" else None,
            "sample_count": report.sample_count,
            "support_count": report.support_count,
            "effective_sample_size": report.effective_sample_size,
            "weight_sum": report.weight_sum,
            "confidence_interval": list(ci[0]) if ci[0] else None,
            "confidence_interval_method": ci[1],
            "diagnostics": _safe(report.diagnostics),
            "decision": "not_applicable",
            "lineage": {
                "source": "ope",
                "tenant_id": report.tenant_id, "env": report.env,
                "suite_id": suite.id, "suite_key": suite.suite_key,
                "candidate_id": report.candidate_id,
                "policy_version": report.policy_version,
                "run_key": run_key,
                "run_identity": run_identity,
            },
        }
        try:
            async with session.begin_nested():
                if evaluator is None:
                    evaluator = await registry_repo.create_evaluator_version(
                        session, evaluator_key=self.evaluator_key, kind="policy_ope",
                        config=config, tenant_id=report.tenant_id,
                        description="IPS/SNIPS policy offline evaluator")
                run = await registry_repo.persist_run(
                    session, suite_id=suite.id, run_key=run_key,
                    tenant_id=report.tenant_id, trigger="ope",
                    candidate_id=report.candidate_id, include_held_out=False,
                    gate_passed=None, pass_rate=None,
                    visible_pass_rate=None,
                    held_out_pass_rate=None)
                result = await registry_repo.persist_result(
                    session, run_id=run.id, case_id=case.id,
                    tenant_id=report.tenant_id, held_out=False, passed=False,
                    # OPE estimates are diagnostics, not a [0, 1] gate score.
                    soft_score=0.0, compliance=False,
                    variance=payload["variance"],
                    evidence=evidence, evaluator_id=evaluator.id)
        except Exception as exc:
            raise OPEEvalRegistryError("eval_registry_repository_failure") from exc
        reloaded_run = await session.scalar(select(EvalRegistryRun).where(
            EvalRegistryRun.id == run.id, EvalRegistryRun.tenant_id == report.tenant_id))
        reloaded_result = await session.scalar(select(EvalRegistryResult).where(
            EvalRegistryResult.id == result.id,
            EvalRegistryResult.tenant_id == report.tenant_id))
        if reloaded_run is None or reloaded_result is None:
            raise OPEEvalRegistryError("eval_registry_readback_failure")
        return OPERegistryWrite(evaluator=evaluator, run=reloaded_run,
                                result=reloaded_result,
                                payload_fingerprint=fingerprint,
                                confidence_interval=ci[0],
                                lineage=dict(evidence["lineage"]), idempotent=False)


async def persist_ope_report(session: AsyncSession, report: OPEReport, *,
                             suite_id: str | None = None,
                             case_id: str | None = None,
                             evaluator_key: str = "policy_ope") -> OPERegistryWrite:
    """Functional adapter entry point for schedulers and policy pipelines."""
    return await OPEEvalRegistryAdapter(evaluator_key=evaluator_key).persist(
        session, report, suite_id=suite_id, case_id=case_id)


__all__ = [
    "OPEEvalRegistryAdapter", "OPEEvalRegistryError", "OPERegistryWrite",
    "persist_ope_report",
]
