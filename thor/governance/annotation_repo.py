"""标注任务（``app.domain.annotation_models.AnnotationTask``）的持久化 +
提交联动操作面（三期批次 3B5-1，docs/phase3/batch3B-plan.md §7）。

配对关系与 ``app.infra.eval_registry_repo`` 之于 ``app.domain.eval_models``
相同：domain 侧只放 ORM 定义，会话相关的操作（创建期校验、原子领取的
CAS 更新、提交时的载荷类型校验、成功提交后回写 ``EvalRegistryResult``）
放这里。此外，本模块还承担了 ``agent.intelligence.eval_registry.service``
在 Eval 那条链路里担任的"编排/组装"角色（本任务的范围说明把
``agent.intelligence`` 整体列为不可修改区，只允许消费其中已存在的
``eval_registry_repo.persist_result``——因此标注这条链路的编排逻辑不落
``intelligence/``，直接并入 infra 层，比另起一个新的 intelligence 子包
更省一次跨层引用，也不违反任务边界）。

## 提交联动口径（score/label -> EvalRegistryResult，preference_pair 只落任务）

``submit_task`` 对 ``task_type in ("score", "label")`` 在状态机转移成功后
调用 ``app.infra.eval_registry_repo.persist_result``——按
``app.domain.eval_models`` 模块 docstring 的既定分工，``persist_result``
本身已经是"同一 (run_id, case_id) 幂等落库"的实现，这里不重新发明幂等
语义，只是把标注提交的载荷字段映射成它的参数。``evaluator_id`` 固定挂靠
一个 ``kind="human"`` 的 ``EvalRegistryEvaluator`` 行
（``get_or_create_human_evaluator``），标记这条结果的打分来源是人工标注
而不是 A/B 层引擎判定或 LLM Judge——``Score.gate()`` 判定权威不变
（ADR-09），人工标注只是新增了一种能产出 ``EvalRegistryResult`` 行的来源。

``preference_pair`` 类提交不触碰 ``eval_registry_results``——偏好对不是
"过/不过"判定，只落 ``AnnotationTask.submission_payload``，留给 3B5-3
（驳回样本/偏好对入 Preference 池）接手，见 batch3B-plan.md §7「后续批次
钩子」表「Preference 池表含 §34 治理字段」一行。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.annotation_models import (AnnotationTask, AnnotationTaskError,
                                          DEFAULT_CLAIM_TTL_SECONDS,
                                          HUMAN_EVALUATOR_KEY,
                                          HUMAN_EVALUATOR_KIND, TASK_STATUSES,
                                          TASK_TYPES)
from thor.domain.eval_models import (EvalRegistryCase, EvalRegistryEvaluator,
                                    EvalRegistryResult, EvalRegistryRun)
from thor.domain.models import now
from thor.governance import eval_registry_repo as eval_repo


class AnnotationNotFoundError(Exception):
    """任务 / 引用的 run / case 未找到（API 层据此转 404）。"""


class AnnotationConflictError(Exception):
    """状态机 CAS 更新时 ``rowcount == 0``——目标行已被并发操作改走（领取
    竞态的第二个到达者 / 对已提交或已过期任务重复提交）。API 层据此转
    409：不是"参数不对"（422），是"这个资源现在的状态不允许这个操作"。
    """


class AnnotationForbiddenError(PermissionError):
    """非领取人尝试提交（API 层据此转 403）。"""


class AnnotationValidationError(AnnotationTaskError):
    """提交载荷未通过按 ``task_type`` 的形状校验（API 层据此转 422）。"""


# ---------------------------------------------------------------- Evaluator 挂靠

async def get_or_create_human_evaluator(
        session: AsyncSession, *, tenant_id: str) -> EvalRegistryEvaluator:
    """按 ``(tenant_id, HUMAN_EVALUATOR_KEY)`` 幂等取/建一行 ``kind="human"``
    的 Evaluator——同一租户下所有标注提交共享这一个 Evaluator 版本行,不是
    每次提交都新建一行(那样 Evaluator 表会随标注量线性膨胀,也失去了
    "同一评测器"的可追溯意义)。"""
    row = await session.scalar(select(EvalRegistryEvaluator).where(
        EvalRegistryEvaluator.tenant_id == tenant_id,
        EvalRegistryEvaluator.evaluator_key == HUMAN_EVALUATOR_KEY))
    if row is not None:
        return row
    row = EvalRegistryEvaluator(
        tenant_id=tenant_id, evaluator_key=HUMAN_EVALUATOR_KEY, version=1,
        kind=HUMAN_EVALUATOR_KIND,
        description="human annotation submissions (3B5-1)")
    session.add(row)
    await session.flush()
    return row


# ---------------------------------------------------------------- 创建 / 列表

def _validate_target_refs(task_type: str, run_id: str | None,
                          case_id: str | None,
                          decision_id: str | None) -> None:
    if task_type in ("score", "label"):
        if not run_id or not case_id:
            raise AnnotationValidationError(
                f"task_type={task_type!r} requires both run_id and case_id "
                "(submission must resolve to a unique EvalRegistryResult "
                "(run_id, case_id) row)")
    if not (run_id or case_id or decision_id):
        raise AnnotationValidationError(
            "annotation task requires at least one target reference "
            "(run_id / case_id / decision_id)")


async def create_task(
        session: AsyncSession, *, tenant_id: str, task_type: str,
        run_id: str | None = None, case_id: str | None = None,
        decision_id: str | None = None, instructions: str = "",
        claim_ttl_seconds: int = DEFAULT_CLAIM_TTL_SECONDS,
        consent_scope: str = "none", source: str = "human_annotation",
        created_by: str = "") -> AnnotationTask:
    """新建一条待领取标注任务。

    构造期校验（不留到领取/提交时才发现"这任务其实标不了"）：
    1. ``task_type`` 必须是已知枚举值；
    2. 待标对象引用组合合法（见 ``_validate_target_refs``）；
    3. 显式传入的 ``run_id``/``case_id`` 必须在 ``eval_registry_runs``/
       ``eval_registry_cases`` 里真实存在——与 ``eval_registry_repo.
       create_suite_version`` 校验 case 版本引用同一原则："引用了不存在
       的东西"必须在写入这一步就报错，不是留到运行期悄悄跳过。
    """
    if task_type not in TASK_TYPES:
        raise AnnotationValidationError(
            f"unknown task_type: {task_type!r}; must be one of {TASK_TYPES}")
    _validate_target_refs(task_type, run_id, case_id, decision_id)

    if run_id is not None:
        found = await session.scalar(select(EvalRegistryRun.id).where(
            EvalRegistryRun.id == run_id, EvalRegistryRun.tenant_id == tenant_id))
        if found is None:
            raise AnnotationValidationError(
                f"run_id does not exist in eval_registry_runs: {run_id!r}")
    if case_id is not None:
        found = await session.scalar(select(EvalRegistryCase.id).where(
            EvalRegistryCase.id == case_id,
            EvalRegistryCase.tenant_id == tenant_id))
        if found is None:
            raise AnnotationValidationError(
                f"case_id does not exist in eval_registry_cases: {case_id!r}")

    task = AnnotationTask(
        tenant_id=tenant_id, task_type=task_type, status="pending",
        target_run_id=run_id, target_case_id=case_id,
        target_decision_id=decision_id, instructions=instructions,
        claim_ttl_seconds=max(1, int(claim_ttl_seconds)),
        consent_scope=consent_scope or "none",
        source=source or "human_annotation", created_by=created_by)
    session.add(task)
    await session.flush()
    return task


async def list_tasks(session: AsyncSession, *, tenant_id: str,
                     status: str | None = None,
                     task_type: str | None = None,
                     limit: int = 200) -> list[AnnotationTask]:
    q = select(AnnotationTask).where(AnnotationTask.tenant_id == tenant_id)
    if status:
        q = q.where(AnnotationTask.status == status)
    if task_type:
        q = q.where(AnnotationTask.task_type == task_type)
    q = q.order_by(AnnotationTask.created_at).limit(max(1, min(limit, 1000)))
    return list((await session.scalars(q)).all())


async def get_task(session: AsyncSession, *, task_id: str,
                   tenant_id: str) -> AnnotationTask | None:
    return await session.scalar(select(AnnotationTask).where(
        AnnotationTask.id == task_id, AnnotationTask.tenant_id == tenant_id))


# ---------------------------------------------------------------- 领取（原子）

async def claim_task(session: AsyncSession, *, task_id: str, tenant_id: str,
                     claimed_by: str) -> AnnotationTask:
    """``pending -> claimed`` 原子转移：``UPDATE ... WHERE status =
    'pending'`` 的 ``rowcount`` 是唯一真相源——两个并发请求同时到达时,
    数据库只让其中一条 UPDATE 真正命中该行(行锁天然序列化),另一条
    ``rowcount == 0``，据此转 409。与 ``agent.execution.run_statemachine.
    transition`` 的乐观锁写法同一模式。

    先查一次是为了区分"任务本来就不存在"（404）与"任务存在但状态不对"
    （409）——只用 CAS 的 rowcount 分不出这两种,404 应该比 409 更早出现
    在调用方的错误处理决策树里(不存在的任务不该报"已被别人领走")。
    """
    task = await get_task(session, task_id=task_id, tenant_id=tenant_id)
    if task is None:
        raise AnnotationNotFoundError(f"annotation task not found: {task_id!r}")

    current = now()
    result = await session.execute(
        update(AnnotationTask)
        .where(AnnotationTask.id == task_id, AnnotationTask.status == "pending")
        .values(status="claimed", claimed_by=claimed_by, claimed_at=current,
               updated_at=current))
    if result.rowcount == 0:
        raise AnnotationConflictError(
            f"annotation task {task_id!r} is not claimable "
            f"(current status: {task.status!r})")

    # CAS UPDATE 走的是 Core 层，不经过 ORM 工作单元——同步内存态，避免
    # 调用方拿到一个仍显示旧状态的对象（``session.flush()`` 之后这些同
    # 值列会被 ORM 再写一次，等值写入无副作用）。
    task.status = "claimed"
    task.claimed_by = claimed_by
    task.claimed_at = current
    task.updated_at = current
    await session.flush()
    return task


# ---------------------------------------------------------------- 载荷校验

def _require_bool(payload: dict, key: str, task_type: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise AnnotationValidationError(
            f"{task_type} payload requires boolean {key!r}")
    return value


def validate_submission_payload(task_type: str, payload: dict) -> None:
    """按 ``task_type`` 校验提交载荷的最小形状——只挡"明显标不出结果"的
    形状错误（类型不对/必填缺失），不对载荷做语义正确性判断(标注对不
    对是人的事,这里只保证"能被下游消费")。"""
    if not isinstance(payload, dict):
        raise AnnotationValidationError("submission payload must be an object")

    if task_type == "score":
        score = payload.get("soft_score")
        if (isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not (0.0 <= float(score) <= 1.0)):
            raise AnnotationValidationError(
                "score payload requires numeric soft_score in [0, 1]")
        _require_bool(payload, "passed", task_type)
    elif task_type == "label":
        label = payload.get("label")
        if not isinstance(label, str) or not label.strip():
            raise AnnotationValidationError(
                "label payload requires a non-empty string label")
        _require_bool(payload, "passed", task_type)
    elif task_type == "preference_pair":
        chosen, rejected = payload.get("chosen"), payload.get("rejected")
        if not chosen or not rejected:
            raise AnnotationValidationError(
                "preference_pair payload requires both non-empty 'chosen' "
                "and 'rejected'")
    else:
        raise AnnotationValidationError(f"unknown task_type: {task_type!r}")


# ---------------------------------------------------------------- 提交

async def submit_task(
        session: AsyncSession, *, task_id: str, tenant_id: str,
        submitted_by: str, payload: dict
        ) -> tuple[AnnotationTask, EvalRegistryResult | None]:
    """``claimed -> submitted``：校验领取人=提交人、按类型校验载荷、原子
    转移状态，score/label 类联动写 ``EvalRegistryResult``（幂等，见模块
    docstring），preference_pair 类只落 ``submission_payload``。

    返回 ``(task, eval_result_or_none)``——``eval_result`` 只在
    score/label 类非 None，调用方（API 层）据此决定响应体要不要带
    ``eval_result`` 字段。
    """
    task = await get_task(session, task_id=task_id, tenant_id=tenant_id)
    if task is None:
        raise AnnotationNotFoundError(f"annotation task not found: {task_id!r}")
    if task.status != "claimed":
        raise AnnotationConflictError(
            f"annotation task {task_id!r} is not submittable "
            f"(current status: {task.status!r}, must be 'claimed')")
    if task.claimed_by != submitted_by:
        raise AnnotationForbiddenError(
            f"annotation task {task_id!r} was claimed by "
            f"{task.claimed_by!r}; only the claimant may submit it")

    validate_submission_payload(task.task_type, payload)

    current = now()
    result = await session.execute(
        update(AnnotationTask)
        .where(AnnotationTask.id == task_id, AnnotationTask.status == "claimed",
              AnnotationTask.claimed_by == submitted_by)
        .values(status="submitted", submitted_by=submitted_by,
               submitted_at=current, submission_payload=payload,
               updated_at=current))
    if result.rowcount == 0:
        # 领取人核对与上面已经做过，这里 rowcount==0 只可能是"提交请求
        # 到达之间任务被并发过期回收/重复提交"——同样报冲突，不静默成功。
        raise AnnotationConflictError(
            f"annotation task {task_id!r} concurrently changed before "
            "submission could be recorded")

    task.status = "submitted"
    task.submitted_by = submitted_by
    task.submitted_at = current
    task.submission_payload = dict(payload)
    task.updated_at = current

    eval_result: EvalRegistryResult | None = None
    if task.task_type in ("score", "label"):
        evaluator = await get_or_create_human_evaluator(
            session, tenant_id=tenant_id)
        default_soft = 1.0 if payload.get("passed") else 0.0
        eval_result = await eval_repo.persist_result(
            session, run_id=task.target_run_id, case_id=task.target_case_id,
            tenant_id=tenant_id, held_out=False,
            passed=bool(payload.get("passed", False)),
            soft_score=float(payload.get("soft_score", default_soft)),
            compliance=bool(payload.get("compliance", True)),
            approval_correct=bool(payload.get("approval_correct", True)),
            attribution_valid=bool(payload.get("attribution_valid", True)),
            self_consistency=float(payload.get("self_consistency", 0.0)),
            action_efficiency=float(payload.get("action_efficiency", 0.0)),
            cost_tokens=int(payload.get("cost_tokens", 0)),
            variance=float(payload.get("variance", 0.0)),
            historical_agreement=float(
                payload.get("historical_agreement", 0.0)),
            violated_assertions=list(payload.get("violated_assertions") or []),
            evidence={
                "annotation_task_id": task.id, "task_type": task.task_type,
                "label": payload.get("label", ""),
                "notes": payload.get("notes", "")},
            evaluator_id=evaluator.id)
        task.eval_result_id = eval_result.id

    await session.flush()
    return task, eval_result


# ---------------------------------------------------------------- 过期回收

async def reclaim_expired(
        session: AsyncSession, *, tenant_id: str,
        stale_after_seconds: int | None = None) -> list[AnnotationTask]:
    """扫描该租户下所有 ``claimed`` 任务,把领取后超过 TTL 仍未提交的行
    原子转 ``expired``。

    每行的判定阈值默认取该行自己的 ``claim_ttl_seconds``（创建时按需
    定制的审阅窗口）；``stale_after_seconds`` 非 None 时整体覆盖——运维
    手动巡检想用统一阈值兜底扫一遍时用这个参数,不需要逐行改
    ``claim_ttl_seconds``。

    每行的转移同样走 CAS ``UPDATE ... WHERE status = 'claimed'``：与
    ``claim_task``/``submit_task`` 同一并发安全考虑——巡检扫描到某行时,
    该行可能在同一时刻被提交方抢先转成 ``submitted``,这里的 rowcount
    校验避免把一条刚提交成功的任务错误地打回 ``expired``。
    """
    rows = await list_tasks(session, tenant_id=tenant_id, status="claimed",
                            limit=1000)
    current = now()
    expired: list[AnnotationTask] = []
    for row in rows:
        if row.claimed_at is None:
            continue
        ttl = (stale_after_seconds if stale_after_seconds is not None
              else row.claim_ttl_seconds)
        deadline = row.claimed_at + timedelta(seconds=max(0, int(ttl)))
        if deadline > current:
            continue
        result = await session.execute(
            update(AnnotationTask)
            .where(AnnotationTask.id == row.id,
                  AnnotationTask.status == "claimed")
            .values(status="expired", expired_at=current, updated_at=current))
        if result.rowcount == 0:
            continue
        row.status = "expired"
        row.expired_at = current
        row.updated_at = current
        expired.append(row)
    if expired:
        await session.flush()
    return expired


# ---------------------------------------------------------------- 公开表示

def task_public(row: AnnotationTask) -> dict:
    return {
        "id": row.id, "task_type": row.task_type, "status": row.status,
        "target_run_id": row.target_run_id,
        "target_case_id": row.target_case_id,
        "target_decision_id": row.target_decision_id,
        "instructions": row.instructions,
        "claimed_by": row.claimed_by,
        "claimed_at": row.claimed_at.isoformat() if row.claimed_at else None,
        "claim_ttl_seconds": row.claim_ttl_seconds,
        "submitted_by": row.submitted_by,
        "submitted_at": (row.submitted_at.isoformat()
                        if row.submitted_at else None),
        "submission_payload": dict(row.submission_payload or {}),
        "expired_at": row.expired_at.isoformat() if row.expired_at else None,
        "eval_result_id": row.eval_result_id,
        "consent_scope": row.consent_scope, "source": row.source,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
