"""3G0 bridge from continuous evaluation to the authoritative EvalRegistry.

The continuous coordinator owns trigger/dedupe/alert state.  This adapter owns
only the injected ``BaselineRepository`` boundary: it resolves an existing
tenant-scoped suite version and member case, compares against prior completed
records, and records the current output through ``app.infra.eval_registry_repo``.
It creates no parallel tables and never turns a score into a gate decision
without an explicit :class:`BaselineDecision`.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from numbers import Real
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.intelligence.continuous.eval import (
    BaselineDecision,
    EvalRun,
    EvaluationOutput,
    TriggerEvent,
)
from agent.domain.eval_models import (
    EvalRegistryCase,
    EvalRegistryEvaluator,
    EvalRegistryResult,
    EvalRegistryRun,
    EvalRegistrySuite,
)
from agent.governance import eval_registry_repo as registry_repo


class ContinuousEvalRegistryError(ValueError):
    """Stable adapter failure; raw database/input details never escape."""


_SENSITIVE_MARKERS = (
    "token", "password", "secret", "credential", "authorization", "cookie",
    "api_key", "apikey", "private_key", "privatekey",
)
_URL_USERINFO = re.compile(r"([a-z][a-z0-9+.-]*://)([^/@\s]+)(@)", re.IGNORECASE)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in sorted(
            value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _safe(value: Any) -> Any:
    value = _jsonable(value)
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if any(marker in normalized for marker in _SENSITIVE_MARKERS):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = _safe(item)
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


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ContinuousEvalRegistryError(f"{name}_invalid")
    result = float(value)
    if not math.isfinite(result):
        raise ContinuousEvalRegistryError(f"{name}_invalid")
    return result


@dataclass(frozen=True)
class ContinuousEvalRegistryWrite:
    evaluator: EvalRegistryEvaluator
    run: EvalRegistryRun
    result: EvalRegistryResult
    payload_fingerprint: str
    idempotent: bool


class ContinuousEvalRegistryAdapter:
    """Tenant-bound ``BaselineRepository`` backed by existing EvalRegistry rows."""

    def __init__(self, session: AsyncSession, *, tenant_id: str,
                 case_key: str, case_version: int,
                 evaluator_key: str = "continuous_eval",
                 minimum_baseline_count: int = 2,
                 regression_delta: float = 0.0) -> None:
        if not isinstance(session, AsyncSession):
            raise ContinuousEvalRegistryError("session_required")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ContinuousEvalRegistryError("tenant_id_required")
        if not isinstance(case_key, str) or not case_key.strip():
            raise ContinuousEvalRegistryError("case_key_required")
        if isinstance(case_version, bool) or not isinstance(case_version, int) or case_version < 1:
            raise ContinuousEvalRegistryError("case_version_invalid")
        if not isinstance(evaluator_key, str) or not evaluator_key.strip():
            raise ContinuousEvalRegistryError("evaluator_key_required")
        if (isinstance(minimum_baseline_count, bool) or
                not isinstance(minimum_baseline_count, int) or minimum_baseline_count < 1):
            raise ContinuousEvalRegistryError("minimum_baseline_count_invalid")
        regression_delta = _finite(regression_delta, "regression_delta")
        if regression_delta < 0:
            raise ContinuousEvalRegistryError("regression_delta_invalid")
        self.session = session
        self.tenant_id = tenant_id.strip()
        self.case_key = case_key.strip()
        self.case_version = case_version
        self.evaluator_key = evaluator_key.strip()
        self.minimum_baseline_count = minimum_baseline_count
        self.regression_delta = regression_delta

    async def _scope(self, event: TriggerEvent) -> tuple[EvalRegistrySuite, EvalRegistryCase]:
        if event.tenant_id != self.tenant_id:
            raise ContinuousEvalRegistryError("tenant_scope_conflict")
        suite = await self.session.scalar(select(EvalRegistrySuite).where(
            EvalRegistrySuite.tenant_id == self.tenant_id,
            EvalRegistrySuite.suite_key == event.suite_key,
            EvalRegistrySuite.version == event.suite_version))
        if suite is None:
            raise ContinuousEvalRegistryError("suite_version_not_found")
        case = await self.session.scalar(select(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == self.tenant_id,
            EvalRegistryCase.case_key == self.case_key,
            EvalRegistryCase.version == self.case_version))
        if case is None:
            raise ContinuousEvalRegistryError("case_version_not_found")
        refs = suite.case_refs if isinstance(suite.case_refs, list) else []
        if not any(isinstance(ref, Mapping)
                   and ref.get("case_key") == case.case_key
                   and ref.get("version") == case.version for ref in refs):
            raise ContinuousEvalRegistryError("case_not_in_suite")
        return suite, case

    async def validate_trigger_scope(self, *, event: TriggerEvent,
                                     suite_id: str) -> Mapping[str, Any] | None:
        """Validate a transport claim before a continuous-eval mutation.

        ``suite_id`` is the immutable registry row id for the advertised
        suite key/version.  The event boundary calls this before runner work;
        compare/record retain their existing checks as defense in depth.
        """
        if not isinstance(suite_id, str) or not suite_id.strip():
            raise ContinuousEvalRegistryError("suite_id_required")
        suite, _case = await self._scope(event)
        if suite.id != suite_id.strip():
            raise ContinuousEvalRegistryError("suite_id_scope_conflict")
        # A transport replay may arrive after the consumer process restarted.
        # Reuse persisted Registry evidence (rather than a second delivery
        # table) to reject a reused event id whose immutable trigger lineage
        # has changed before runner work or a registry mutation begins.
        rows = (await self.session.execute(
            select(EvalRegistryRun, EvalRegistryResult)
            .join(EvalRegistryResult,
                  EvalRegistryResult.run_id == EvalRegistryRun.id)
            .where(EvalRegistryRun.tenant_id == self.tenant_id,
                   EvalRegistryResult.tenant_id == self.tenant_id))).all()
        expected_lineage = event.as_lineage()
        matches: list[tuple[EvalRegistryRun, EvalRegistryResult, Mapping[str, Any]]] = []
        for existing_run, existing_result in rows:
            evidence = existing_result.evidence
            if not isinstance(evidence, Mapping):
                continue
            lineage = evidence.get("trigger_lineage")
            if not isinstance(lineage, Mapping):
                continue
            if lineage.get("trigger_event_id") != event.event_id:
                continue
            if _jsonable(lineage) != _jsonable(expected_lineage):
                raise ContinuousEvalRegistryError("event_id_payload_conflict")
            status = evidence.get("decision_status")
            run_id = evidence.get("continuous_run_id")
            if status not in {"no_regression", "insufficient_baseline"} or \
                    not isinstance(run_id, str) or not run_id:
                raise ContinuousEvalRegistryError("event_replay_receipt_invalid")
            if (existing_run.suite_id != suite.id or
                    existing_result.case_id != _case.id or
                    existing_result.run_id != existing_run.id or
                    evidence.get("tenant_id") != self.tenant_id or
                    evidence.get("env") != event.env or
                    evidence.get("suite_key") != event.suite_key or
                    evidence.get("suite_version") != event.suite_version or
                    evidence.get("case_key") != _case.case_key or
                    evidence.get("case_version") != _case.version or
                    evidence.get("run_key") != existing_run.run_key):
                raise ContinuousEvalRegistryError("event_replay_receipt_invalid")
            matches.append((existing_run, existing_result, evidence))
        if not matches:
            return None
        if len(matches) != 1:
            # Registry has no independent delivery table.  More than one
            # result for the same immutable event is ambiguous and cannot
            # honestly be acknowledged as one durable replay.
            raise ContinuousEvalRegistryError("event_replay_receipt_ambiguous")
        _run, _result, evidence = matches[0]
        # This is a durable replay receipt, not a new evaluation.  Its exact
        # shape is checked again by the transport consumer before broker ack.
        return {
            "event_id": event.event_id,
            "fingerprint": expected_lineage.get("trigger_envelope_fingerprint", ""),
            "scope": (event.tenant_id, event.env, suite.id,
                      event.suite_key, event.suite_version),
            "status": evidence["decision_status"],
            "run_id": evidence["continuous_run_id"],
            "lineage": expected_lineage,
        }

    @staticmethod
    def _validate_call(event: TriggerEvent, run: EvalRun,
                       result: EvaluationOutput) -> None:
        if not isinstance(event, TriggerEvent) or not isinstance(run, EvalRun):
            raise ContinuousEvalRegistryError("call_scope_invalid")
        if not isinstance(result, EvaluationOutput):
            raise ContinuousEvalRegistryError("evaluation_output_invalid")
        if (run.tenant_id, run.env, run.suite_key, run.suite_version) != event.scope:
            raise ContinuousEvalRegistryError("run_scope_conflict")
        if not isinstance(run.run_key, str) or not run.run_key.strip():
            raise ContinuousEvalRegistryError("run_key_required")
        _finite(result.score, "score")

    async def compare(self, *, event: TriggerEvent, run: EvalRun,
                      result: EvaluationOutput) -> BaselineDecision:
        self._validate_call(event, run, result)
        suite, case = await self._scope(event)
        rows = (await self.session.execute(
            select(EvalRegistryRun, EvalRegistryResult)
            .join(EvalRegistryResult, EvalRegistryResult.run_id == EvalRegistryRun.id)
            .where(EvalRegistryRun.tenant_id == self.tenant_id,
                   EvalRegistryRun.suite_id == suite.id,
                   EvalRegistryResult.tenant_id == self.tenant_id,
                   EvalRegistryResult.case_id == case.id))).all()
        scores: list[float] = []
        for historical_run, historical_result in rows:
            if historical_run.run_key == run.run_key:
                continue
            evidence = historical_result.evidence
            if not isinstance(evidence, Mapping):
                continue
            if (evidence.get("tenant_id") != self.tenant_id or
                    evidence.get("env") != event.env or
                    evidence.get("suite_key") != event.suite_key or
                    evidence.get("suite_version") != event.suite_version or
                    evidence.get("case_key") != case.case_key or
                    evidence.get("case_version") != case.version):
                continue
            if historical_result.passed is not True:
                continue
            if evidence.get("decision_status") == "regressed":
                continue
            try:
                scores.append(_finite(historical_result.soft_score, "baseline_score"))
            except ContinuousEvalRegistryError:
                continue
        if len(scores) < self.minimum_baseline_count:
            return BaselineDecision(
                status="insufficient_baseline", baseline_count=len(scores),
                detail="insufficient persisted baseline")
        baseline_score = sum(scores) / len(scores)
        if result.score < baseline_score - self.regression_delta:
            return BaselineDecision(
                status="regressed", baseline_count=len(scores),
                baseline_score=baseline_score, detail="score regressed from baseline")
        return BaselineDecision(
            status="no_regression", baseline_count=len(scores),
            baseline_score=baseline_score)

    def _payload(self, *, event: TriggerEvent, run: EvalRun,
                 result: EvaluationOutput, decision: BaselineDecision,
                 suite: EvalRegistrySuite, case: EvalRegistryCase) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id, "env": event.env,
            "suite_key": event.suite_key, "suite_version": event.suite_version,
            "trigger_lineage": event.as_lineage(),
            "case_key": case.case_key, "case_version": case.version,
            "run_key": run.run_key, "score": _finite(result.score, "score"),
            "continuous_run_id": run.run_id,
            "passed": result.passed, "sample_count": result.sample_count,
            "metrics": _safe(result.metrics), "evidence": _safe(result.evidence),
            "decision_status": decision.status,
            "baseline_count": decision.baseline_count,
            "baseline_score": (_finite(decision.baseline_score, "baseline_score")
                                if decision.baseline_score is not None else None),
            "decision_detail": _safe(decision.detail),
        }

    async def record(self, *, event: TriggerEvent, run: EvalRun,
                     result: EvaluationOutput,
                     decision: BaselineDecision) -> ContinuousEvalRegistryWrite:
        self._validate_call(event, run, result)
        if not isinstance(decision, BaselineDecision):
            raise ContinuousEvalRegistryError("baseline_decision_invalid")
        suite, case = await self._scope(event)
        payload = self._payload(event=event, run=run, result=result,
                                decision=decision, suite=suite, case=case)
        fingerprint = _digest(payload)
        existing = await self.session.scalar(select(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == self.tenant_id,
            EvalRegistryRun.run_key == run.run_key))
        if existing is not None:
            existing_result = await self.session.scalar(select(EvalRegistryResult).where(
                EvalRegistryResult.run_id == existing.id,
                EvalRegistryResult.case_id == case.id,
                EvalRegistryResult.tenant_id == self.tenant_id))
            if existing_result is None:
                raise ContinuousEvalRegistryError("run_key_missing_result")
            if (existing.suite_id != suite.id or
                    (existing_result.evidence or {}).get("payload_fingerprint") != fingerprint):
                raise ContinuousEvalRegistryError("payload_conflict")
            evaluator = await self.session.scalar(select(EvalRegistryEvaluator).where(
                EvalRegistryEvaluator.id == existing_result.evaluator_id,
                EvalRegistryEvaluator.tenant_id == self.tenant_id))
            if evaluator is None:
                raise ContinuousEvalRegistryError("evaluator_missing")
            return ContinuousEvalRegistryWrite(
                evaluator=evaluator, run=existing, result=existing_result,
                payload_fingerprint=fingerprint, idempotent=True)

        config = {
            "kind": "continuous_eval", "tenant_id": self.tenant_id,
            "env": event.env, "suite_key": event.suite_key,
            "suite_version": suite.version, "case_key": case.case_key,
            "case_version": case.version,
        }
        evidence = {
            "adapter": "continuous_eval_registry",
            "payload_fingerprint": fingerprint,
            **payload,
            "runner_passed": result.passed,
            "compliance_semantics": "EvaluationOutput has no compliance field",
            "lineage": {**event.as_lineage(), "run_key": run.run_key},
        }
        try:
            async with self.session.begin_nested():
                evaluator_rows = (await self.session.scalars(
                    select(EvalRegistryEvaluator).where(
                        EvalRegistryEvaluator.tenant_id == self.tenant_id,
                        EvalRegistryEvaluator.evaluator_key == self.evaluator_key,
                        EvalRegistryEvaluator.status == "active"))).all()
                evaluator = next((row for row in evaluator_rows
                                  if _jsonable(row.config) == _jsonable(config)), None)
                if evaluator is None:
                    evaluator = await registry_repo.create_evaluator_version(
                        self.session, evaluator_key=self.evaluator_key,
                        kind="continuous_eval", config=config,
                        tenant_id=self.tenant_id,
                        description="continuous scheduled/drift evaluator")
                stored_run = await registry_repo.persist_run(
                    self.session, suite_id=suite.id, run_key=run.run_key,
                    tenant_id=self.tenant_id, trigger=event.trigger,
                    include_held_out=True,
                    gate_passed=(decision.status == "no_regression" and result.passed is True),
                    pass_rate=None, visible_pass_rate=None,
                    held_out_pass_rate=None, started_at=run.started_at,
                    completed_at=run.started_at)
                stored_result = await registry_repo.persist_result(
                    self.session, run_id=stored_run.id, case_id=case.id,
                    tenant_id=self.tenant_id, held_out=False, passed=result.passed,
                    soft_score=result.score, compliance=False,
                    evidence=evidence, evaluator_id=evaluator.id)
        except ContinuousEvalRegistryError:
            raise
        except Exception as exc:
            raise ContinuousEvalRegistryError("repository_failure") from exc
        reloaded_run = await self.session.scalar(select(EvalRegistryRun).where(
            EvalRegistryRun.id == stored_run.id,
            EvalRegistryRun.tenant_id == self.tenant_id))
        reloaded_result = await self.session.scalar(select(EvalRegistryResult).where(
            EvalRegistryResult.id == stored_result.id,
            EvalRegistryResult.tenant_id == self.tenant_id))
        if reloaded_run is None or reloaded_result is None:
            raise ContinuousEvalRegistryError("readback_failure")
        try:
            # Broker ack is only legal after the Registry authority's run and
            # result are visible to a different consumer/session.  A nested
            # transaction alone would otherwise be rolled back when this
            # injected session closes, leaving a false durable receipt.
            await self.session.commit()
        except Exception as exc:
            await self.session.rollback()
            raise ContinuousEvalRegistryError("durable_commit_failed") from exc
        return ContinuousEvalRegistryWrite(
            evaluator=evaluator, run=reloaded_run, result=reloaded_result,
            payload_fingerprint=fingerprint, idempotent=False)


__all__ = [
    "ContinuousEvalRegistryAdapter", "ContinuousEvalRegistryError",
    "ContinuousEvalRegistryWrite",
]
