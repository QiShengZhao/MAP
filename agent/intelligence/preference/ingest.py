"""Preference Pool 两条入池通路的摄入实现（三期批次 3B5-3，
docs/phase3/batch3B-plan.md §7）。

两个公开函数对应批次计划点名的两条通路（见
``app.domain.preference_models`` 模块 docstring「两条入池通路」）：

- ``ingest_rejection``：N3 驳回捕获通路升级——从
  ``agent.intelligence.eval_registry.capture``（3B0-2，本任务上游①）产出的
  ``EvalRegistryCase``（``dataset_key="rejection_capture"``）或直接参数
  生成 **single-sided** 的 rejected 侧记录。
- ``ingest_annotation_pair``：从 ``app.domain.annotation_models.
  AnnotationTask``（3B5-1，本任务上游②）``task_type="preference_pair"``
  且已 ``submitted`` 的任务生成**完整对**。

两条函数都是幂等的：按各自派生的 ``pair_key`` 查一次，存在则原地更新，
不存在则插入新行——与 ``agent.intelligence.eval_registry.capture.
capture_rejection_case``/``agent.intelligence.reward.compute.persist_reward``
同一幂等写法（select-then-upsert，不依赖数据库层 UPSERT 语法，跨方言
一致）。

## 幂等键设计：两条通路各自的命名空间前缀，互不冲突

``PreferencePair.pair_key`` 在 ``(tenant_id, pair_key)`` 上唯一
（``preference_models.PreferencePair.__table_args__``）。两条通路各自的
key 都是**确定性、可重放**的派生值，同一底层事件不论被摄入几次都落回
同一行：

- ``rejection_pair_key(decision_id)`` = ``f"rejection:{decision_id}"``——
  一次真实驳回只产生一个 ``decision_id``（``AgentDecision`` 天然唯一），
  用它做 key 与 ``capture.rejection_case_key`` 同一设计理由（该函数
  docstring："由 decision_id 派生——一次驳回只产生一条 AgentDecision，
  decision_id 天然唯一"）。**不复用** ``capture.rejection_case_key`` 本身
  的返回值（那是 ``eval_registry_cases.case_key`` 的命名空间，
  ``"legacy_rejection:..."`` 前缀），本表开自己的前缀（``"rejection:"``），
  两张表的 key 命名空间不共享是有意为之——避免"改一张表的 key 格式
  意外影响另一张表"这种耦合。
- ``annotation_pair_key(task_id)`` = ``f"annotation_task:{task_id}"``——
  一个 ``task_type="preference_pair"`` 的 ``AnnotationTask`` 提交成功后
  ``id`` 不变，一个任务对应恰好一次完整对摄入，用任务 id 做 key 同样是
  最省事、天然唯一的选择（不需要另外拼 chosen/rejected 两个 decision_id
  当 key——那样反而要处理"谁在前谁在后"的排序歧义）。

两个前缀（``"rejection:"``/``"annotation_task:"``）保证即使未来某个
``decision_id`` 恰好等于某个 ``task_id`` 的字面值（几乎不可能，两者都是
uuid，但命名空间前缀让这种巧合也不构成冲突），也不会在 ``pair_key`` 上
撞车。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.annotation_models import AnnotationTask
from agent.domain.eval_models import EvalRegistryCase
from agent.domain.models import now
from agent.domain.preference_models import (PAIR_SOURCE_AUTO_REJECTION,
                                          PAIR_SOURCE_HUMAN_ANNOTATION,
                                          PreferencePair, PreferencePairError,
                                          validate_pair_shape)
from agent.intelligence.eval_registry.capture import DATASET_KEY as \
    REJECTION_DATASET_KEY
from agent.intelligence.eval_registry.capture import SOURCE as \
    REJECTION_CASE_SOURCE

__all__ = [
    "rejection_pair_key", "annotation_pair_key",
    "ingest_rejection", "ingest_annotation_pair",
]


def rejection_pair_key(decision_id: str) -> str:
    """``auto_rejection`` 通路的确定性、可重放 pair_key，见模块 docstring
    「幂等键设计」。"""
    return f"rejection:{decision_id}"


def annotation_pair_key(task_id: str) -> str:
    """``human_annotation`` 通路的确定性、可重放 pair_key，见模块
    docstring「幂等键设计」。"""
    return f"annotation_task:{task_id}"


async def _get_existing(
        session: AsyncSession, *, tenant_id: str, pair_key: str,
        ) -> PreferencePair | None:
    stmt = select(PreferencePair).where(
        PreferencePair.tenant_id == tenant_id,
        PreferencePair.pair_key == pair_key)
    return (await session.execute(stmt)).scalar_one_or_none()


# ---------------------------------------------------------------- 通路①：auto_rejection

async def ingest_rejection(
        session: AsyncSession, *, tenant_id: str,
        case: EvalRegistryCase | None = None,
        decision_id: str | None = None,
        reason: str = "",
        snapshot: dict | None = None,
        consent_scope: str = "none") -> PreferencePair:
    """从驳回捕获形态生成 rejected 侧 single-sided 记录，幂等。

    两种调用形态（任一即可，``case`` 优先）：

    1. ``case`` 传一行 3B0-2 双写产出的 ``EvalRegistryCase``
       （``dataset_key="rejection_capture"``）——``decision_id``/
       ``reason``/``snapshot`` 从其 ``input_snapshot`` 里的
       ``legacy_decision_id``/``legacy_rejected_reason`` 键与快照本身反
       推（``capture.capture_rejection_case`` 落库时正是塞的这两个溯源
       键，见该函数 docstring），不需要调用方重复传一遍已经在 case 行里
       的东西。
    2. 不传 ``case``，直接传 ``decision_id``/``reason``/``snapshot`` 三个
       裸参数——对应任务说明「直接参数」这一分支，给还没有
       ``EvalRegistryCase`` 行、或调用方就是想跳过 Registry 直接摄入的
       场景用（比如未来某条不经过 3B0-2 双写的驳回来源）。

    ``consent_scope`` 必须由调用方显式传（默认最严格的 ``"none"``）——
    ``EvalRegistryCase`` 没有 consent 概念可继承（与
    ``ingest_annotation_pair`` 能直接继承 ``AnnotationTask.consent_scope``
    不同，见该函数文档）。

    幂等：按 ``rejection_pair_key(decision_id)`` 查一次，存在就原地更新
    ``rejected_snapshot``/``rejected_source``/``consent_scope``/
    ``origin_case_id``，不新增行——同一次真实驳回被重复摄入（比如上层
    重试、或对存量 ``rejection_capture`` case 做批量回填时重跑）应该
    落回同一行，不是每次都长出一条新记录。这一行的 ``status`` 恒为
    ``"rejected_only"``——本函数不判断、也不改动 chosen 侧（那是配对
    routine 的事，不在本任务范围，见 ``preference_models`` 模块
    docstring）。
    """
    if case is not None:
        if case.dataset_key != REJECTION_DATASET_KEY:
            raise PreferencePairError(
                f"ingest_rejection: case.dataset_key={case.dataset_key!r} "
                f"is not {REJECTION_DATASET_KEY!r}; only rejection-capture "
                "cases can seed a preference pair's rejected side")
        snapshot_dict = dict(case.input_snapshot or {})
        resolved_decision_id = (
            snapshot_dict.get("legacy_decision_id") or decision_id)
        resolved_reason = snapshot_dict.get(
            "legacy_rejected_reason", reason)
        resolved_snapshot = snapshot_dict
        origin_case_id = case.id
    else:
        resolved_decision_id = decision_id
        resolved_reason = reason
        resolved_snapshot = dict(snapshot or {})
        origin_case_id = None

    if not resolved_decision_id:
        raise PreferencePairError(
            "ingest_rejection requires a decision_id, either passed "
            "directly or derivable from case.input_snapshot"
            "['legacy_decision_id']")

    rejected_snapshot = dict(resolved_snapshot)
    rejected_snapshot.setdefault("rejected_reason", resolved_reason)

    validate_pair_shape(
        rejected_decision_id=resolved_decision_id,
        rejected_snapshot=rejected_snapshot,
        rejected_source=REJECTION_CASE_SOURCE)

    pair_key = rejection_pair_key(resolved_decision_id)
    existing = await _get_existing(
        session, tenant_id=tenant_id, pair_key=pair_key)
    if existing is not None:
        existing.rejected_decision_id = resolved_decision_id
        existing.rejected_snapshot = rejected_snapshot
        existing.rejected_source = REJECTION_CASE_SOURCE
        existing.consent_scope = consent_scope or "none"
        existing.origin_case_id = origin_case_id
        existing.updated_at = now()
        pair = existing
    else:
        pair = PreferencePair(
            tenant_id=tenant_id, pair_key=pair_key, status="rejected_only",
            rejected_decision_id=resolved_decision_id,
            rejected_snapshot=rejected_snapshot,
            rejected_source=REJECTION_CASE_SOURCE,
            consent_scope=consent_scope or "none",
            source=PAIR_SOURCE_AUTO_REJECTION, origin_case_id=origin_case_id)
        session.add(pair)

    await session.flush()
    return pair


# ---------------------------------------------------------------- 通路②：human_annotation

def _extract_side(payload: dict, key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) and value else None


async def ingest_annotation_pair(
        session: AsyncSession, *, task: AnnotationTask,
        consent_scope: str | None = None) -> PreferencePair:
    """从 3B5-1 已提交的 ``preference_pair`` 标注任务生成完整对，幂等。

    ``task.submission_payload`` 的形状由 ``app.infra.annotation_repo.
    validate_submission_payload`` 在提交时已经校验过一次（要求 ``chosen``/
    ``rejected`` 两键均非空，见该函数 ``elif task_type == "preference_pair"``
    分支）——本函数不信任那次校验必然还成立（payload 是已落库的 JSON，
    经手过网络/序列化，「判据静默做错事」这条纪律要求任何消费方读取时
    都自己再核一遍类型，而不是假设写入时校验过就永远可信，见
    ``agent.intelligence.reward.compute`` 模块 docstring「缺失信号语义」
    同一原则的另一处应用）：这里额外要求两值必须是**字符串**（对齐
    ``AnnotationTask`` 模块 docstring 对 ``preference_pair`` 载荷的既定
    形状说明——"两侧决策 id 目前放在 submission_payload 里"，典型形态是
    两个 decision_id 字符串），不是字符串（比如漏填、类型写错）一律拒绝
    ，不静默降级成"半个 pair"。

    ``task.tenant_id`` 直接作为落库的 ``tenant_id``——调用方不需要单独
    再传一遍已经在 ``task`` 上的字段。

    ``consent_scope``：默认 ``None`` 时直接继承 ``task.consent_scope``
    （3B5-1 创建任务时已经按 §34 精神算过一次的现成值，见
    ``app.domain.annotation_models`` 模块 docstring「治理字段钩子」一
    节）,不重新计算；调用方也可以显式传一个值覆盖它（比如任务创建之后
    租户 consent 设置发生了变化,调用方想用摄入时刻的新值而不是任务创建
    时刻的旧值——两种口径都合理,由调用方按场景选,本函数只提供"默认继承"
    这一条省心路径,不强制）。

    幂等：按 ``annotation_pair_key(task.id)`` 查一次，存在就原地更新两侧
    与治理字段，不新增行——同一任务的提交联动被重复调用（比如上层重试）
    应该落回同一行。``status`` 恒为 ``"paired"``——``human_annotation``
    通路从不产出 single-sided 行（两侧引用在提交那一刻就已经同时确定）。
    """
    if task.task_type != "preference_pair":
        raise PreferencePairError(
            f"ingest_annotation_pair: task.task_type={task.task_type!r} "
            "is not 'preference_pair'; only preference_pair tasks can "
            "seed a full preference pair")
    if task.status != "submitted":
        raise PreferencePairError(
            f"ingest_annotation_pair: task {task.id!r} is not submitted "
            f"yet (status={task.status!r}); nothing to ingest")

    payload = task.submission_payload or {}
    chosen_raw = _extract_side(payload, "chosen")
    rejected_raw = _extract_side(payload, "rejected")
    if not rejected_raw:
        raise PreferencePairError(
            f"ingest_annotation_pair: task {task.id!r} submission_payload "
            "is missing a non-empty string 'rejected' decision reference")
    if not chosen_raw:
        raise PreferencePairError(
            f"ingest_annotation_pair: task {task.id!r} submission_payload "
            "is missing a non-empty string 'chosen' decision reference "
            "(annotation-sourced pairs are always full pairs, unlike the "
            "auto_rejection pathway's single-sided rows)")

    extras = {k: v for k, v in payload.items()
             if k not in ("chosen", "rejected")}
    chosen_snapshot = {"decision_id": chosen_raw, **extras}
    rejected_snapshot = {"decision_id": rejected_raw, **extras}

    validate_pair_shape(
        rejected_decision_id=rejected_raw, rejected_snapshot=rejected_snapshot,
        rejected_source=PAIR_SOURCE_HUMAN_ANNOTATION,
        chosen_decision_id=chosen_raw, chosen_snapshot=chosen_snapshot,
        chosen_source=PAIR_SOURCE_HUMAN_ANNOTATION)

    resolved_consent = (
        consent_scope if consent_scope is not None
        else (task.consent_scope or "none"))

    pair_key = annotation_pair_key(task.id)
    existing = await _get_existing(
        session, tenant_id=task.tenant_id, pair_key=pair_key)
    if existing is not None:
        existing.status = "paired"
        existing.chosen_decision_id = chosen_raw
        existing.chosen_snapshot = chosen_snapshot
        existing.chosen_source = PAIR_SOURCE_HUMAN_ANNOTATION
        existing.rejected_decision_id = rejected_raw
        existing.rejected_snapshot = rejected_snapshot
        existing.rejected_source = PAIR_SOURCE_HUMAN_ANNOTATION
        existing.consent_scope = resolved_consent
        existing.origin_task_id = task.id
        existing.updated_at = now()
        pair = existing
    else:
        pair = PreferencePair(
            tenant_id=task.tenant_id, pair_key=pair_key, status="paired",
            chosen_decision_id=chosen_raw, chosen_snapshot=chosen_snapshot,
            chosen_source=PAIR_SOURCE_HUMAN_ANNOTATION,
            rejected_decision_id=rejected_raw,
            rejected_snapshot=rejected_snapshot,
            rejected_source=PAIR_SOURCE_HUMAN_ANNOTATION,
            consent_scope=resolved_consent,
            source=PAIR_SOURCE_HUMAN_ANNOTATION, origin_task_id=task.id)
        session.add(pair)

    await session.flush()
    return pair
