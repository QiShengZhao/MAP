"""OptimizationJob 持久化（三期批次 3C0-1）：引擎侧 Job → 两张表的唯一
合法写入通路。

引擎层（``agent.engine.rsi.optimization_job``）不写库；本模块把一个走完
（或走到一半）生命周期的 ``OptimizationJob`` 投影成
``optimization_jobs`` + ``optimization_candidates`` 行——与
``app.infra.rsi_deployment_repo`` 的层次边界一致。

幂等：job 按 ``id``、candidate 按 ``(job_id, candidate_key)`` upsert，
同一 Job 重复持久化是原地更新不复制行（与 ``persist_reward`` 的幂等键
精神一致）。

审计投影（转-4）：``AppliedRecord.confirmation`` 的三要素（谁/何时/
身份）逐列落 ``human_confirmed_by/at/role``；完整留痕（确认 payload +
gate 批文摘要）落 ``apply_audit`` JSON——批文摘要只记判定要素
（approved/reason/change_type/rsi_level/target），不整只序列化
``SuiteReport``（eval 明细的持久化归 EvalRegistry，不在这里重复落一份
会漂移的拷贝）。
"""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.optimization_models import (OptimizationCandidateRecord,
                                            OptimizationJobRecord)
from thor.engine.rsi.optimization_job import AppliedRecord, OptimizationJob


def _serialize_search_space(job: OptimizationJob) -> dict:
    return {
        "bounds": {name: [lo, hi]
                   for name, (lo, hi) in job.search_space.bounds.items()},
        "choices": {name: list(opts)
                    for name, opts in job.search_space.choices.items()},
    }


def candidate_evidence_digest(*, change_type: str, rsi_level: str,
                              target: str, params: dict,
                              payload: dict) -> str:
    """Canonical digest binding mutable candidate fields to apply evidence."""
    body = json.dumps({
        "change_type": change_type,
        "rsi_level": rsi_level,
        "target": target,
        "params": params,
        "payload": payload,
    }, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _serialize_audit(record: AppliedRecord, *, candidate) -> dict:
    gate = record.gate_report
    return {
        "gate": {
            "approved": gate.approved,
            "reason": gate.reason,
            "change_type": gate.descriptor.change_type.value,
            "rsi_level": gate.descriptor.rsi_level.value,
            "target": gate.descriptor.target,
            "description": gate.descriptor.description,
        },
        "human_confirmation": (record.confirmation.to_dict()
                               if record.confirmation is not None else None),
        "candidate_digest": candidate_evidence_digest(
            change_type=candidate.descriptor.change_type.value,
            rsi_level=candidate.descriptor.rsi_level.value,
            target=candidate.descriptor.target,
            params=dict(candidate.params),
            payload=dict(candidate.payload),
        ),
    }


async def persist_job(session: AsyncSession, job: OptimizationJob, *,
                      tenant_id: str = "", commit: bool = True
                      ) -> OptimizationJobRecord:
    """把 Job 当前状态整体落库（job 行 + 全部 candidate 行）。

    ``commit=False`` is reserved for an outer PLATFORM transaction that must
    persist the gate evidence and its serving-side mutation atomically.
    Existing standalone callers retain the historical commit-on-success
    behavior.
    """
    row = await session.get(OptimizationJobRecord, job.job_id)
    if row is None:
        row = OptimizationJobRecord(id=job.job_id, tenant_id=tenant_id)
        session.add(row)
    row.kind = job.kind
    row.status = job.status.value
    row.objective_metric = job.objective.metric
    row.objective_direction = job.objective.direction
    row.objective_description = job.objective.description
    row.search_space = _serialize_search_space(job)

    existing = {
        cand_row.candidate_key: cand_row
        for cand_row in (await session.scalars(
            select(OptimizationCandidateRecord).where(
                OptimizationCandidateRecord.job_id == job.job_id))).all()
    }
    for candidate in job.candidates:
        cid = candidate.candidate_id
        cand_row = existing.get(cid)
        if cand_row is None:
            cand_row = OptimizationCandidateRecord(
                tenant_id=tenant_id, job_id=job.job_id, candidate_key=cid)
            session.add(cand_row)
        evaluation = job.evaluation_of(cid)
        failure = job.failure_of(cid)
        applied_record = job.applied_record(cid)

        cand_row.change_type = candidate.descriptor.change_type.value
        cand_row.rsi_level = candidate.descriptor.rsi_level.value
        cand_row.target = candidate.descriptor.target
        cand_row.params = dict(candidate.params)
        cand_row.payload = dict(candidate.payload)
        cand_row.experiment_id = candidate.experiment_id
        cand_row.status = ("failed" if failure is not None
                           else "evaluated" if evaluation is not None
                           else "generated")
        cand_row.score = evaluation.score if evaluation is not None else None
        cand_row.reward = evaluation.reward if evaluation is not None else None
        cand_row.rank = job.rank_of(cid)
        cand_row.failure_reason = failure or ""
        cand_row.applied = applied_record is not None
        if applied_record is not None:
            conf = applied_record.confirmation
            cand_row.human_confirmed_by = (conf.confirmed_by
                                           if conf is not None else "")
            cand_row.human_confirmed_at = (conf.confirmed_at
                                           if conf is not None else "")
            cand_row.human_confirmed_role = (conf.actor_role
                                             if conf is not None else "")
            cand_row.apply_audit = _serialize_audit(
                applied_record, candidate=candidate)
        else:
            cand_row.human_confirmed_by = ""
            cand_row.human_confirmed_at = ""
            cand_row.human_confirmed_role = ""
            cand_row.apply_audit = None

    if commit:
        await session.commit()
    else:
        await session.flush()
    return row
