"""驳回样本捕获的双写实现（三期批次 3B0-2，docs/phase3/batch3B-plan.md §2）。

旧通路 ``MAPstore/services/shop_erp/api.py:_capture_rejection_eval_case``（N3，二期
批次 A）只写 ``app.domain.models.EvalCaseRecord``（``eval_cases`` 表，
「只写不读」）。3B0-1 建好了 ``app.domain.eval_models.EvalRegistryCase``
（``eval_registry_cases`` 表）这条新落库通道，本模块把两条通路接起来：
**双写**——旧行照旧产出（字段级不变，逐字节等价），同时新写一行
``EvalRegistryCase``，不删旧行、不改旧行为，遵循二期确立的迁移纪律
（双写并行，不立即封口；封口是 3B 出口的事，见 docs/phase3/plan.md
§3.3「``eval_cases`` 旧写入路径」条目）。

``MAPstore/services/shop_erp/api.py`` 是热点文件（D 线独占），本任务**不改它**；
把 ``_capture_rejection_eval_case`` 的函数体改成调用这里的
``capture_rejection_case`` 是审查会话的外科手术（建议 diff 见任务报告）。
这个函数的签名因此特意设计成能让那处委托只改一行：调用方已经在
``session_for(PLATFORM)`` 会话里、已经准备好 ``tenant_id``/``decision_id``/
``reason``/``snapshot`` 四个值——直接透传即可，不需要调用方多做任何编排。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.eval_models import EvalRegistryCase
from agent.domain.models import EvalCaseRecord

# eval-harness.md §5 的四个来源之一：② 生产捕获（被驳回的决策自动入库为
# 负样本）。dataset_key 是这批样本的分组标签（EvalRegistryCase 文档字符串：
# Dataset 在这里是标签,不是独立生命周期实体）。
DATASET_KEY = "rejection_capture"
SOURCE = "production"


def rejection_case_key(decision_id: str, fallback_row_id: str = "") -> str:
    """驳回样本的确定性、可重放 case_key。

    由 ``decision_id`` 派生——一次驳回只产生一条 ``AgentDecision``，
    ``decision_id`` 天然唯一，用它做 key 既稳定又不需要额外分配一个新
    标识。``backfill.backfill_eval_registry_cases`` 对存量 ``eval_cases``
    行重新推导 case_key 时用的是**同一条公式**（同一行的
    ``EvalCaseRecord.decision_id``）——这保证了同一次真实驳回事件,不论是
    经由本函数（双写，3B0-2 上线之后的新驳回）还是经由存量回填（3B0-2
    上线之前已经写进旧表的历史驳回）迁入 ``eval_registry_cases``，落地的
    都是同一个 case_key，不会因为迁入路径不同而在新表里长出两行代表同一
    件事的记录。

    ``fallback_row_id`` 只在 ``decision_id`` 为空时使用（防御性分支——正常
    调用路径里 ``decision_id`` 来自已 flush 的 ``AgentDecision.id``，不会
    为空；这里兜底是不让空 decision_id 的多条历史脏数据在 case_key 上
    互相覆盖，而不是假设这种情况不存在）。
    """
    basis = decision_id or fallback_row_id
    return f"legacy_rejection:{basis}"


async def capture_rejection_case(
        session: AsyncSession, *, tenant_id: str, decision_id: str,
        reason: str, snapshot: dict,
) -> tuple[EvalCaseRecord, EvalRegistryCase]:
    """把一次驳回样本双写进 ``eval_cases``（旧）与 ``eval_registry_cases``
    （新，3B0-1）。

    旧表那一行的构造与旧实现（``MAPstore/services/shop_erp/api.py`` 的
    ``_capture_rejection_eval_case``）逐字段相同——``tenant_id``/
    ``domain="commerce"``/``tags=["rejected"]``/``decision_id``/
    ``rejected_reason``/``input_snapshot`` 全部照搬，不做任何改写，这是
    「双写并行、旧通路行为不变」这条迁移纪律的直接体现，也是新旧两条
    通路可对比性的前提。

    新表那一行按 3B0-1 的形态写：``case_key`` 用 ``rejection_case_key``
    确定性派生（可重放/可与回填对账）；``source="production"``（
    eval-harness.md §5 来源②）；``version`` 固定为 1——驳回捕获没有「同一
    个 case 升版」的业务概念，每个 decision 对应恰好一个 case。
    ``input_snapshot`` 在旧表原始快照基础上补两个溯源键
    （``legacy_decision_id``/``legacy_rejected_reason``）——旧表已经有独立
    的 ``decision_id``/``rejected_reason`` 列存这两项，新表没有对应列
    （3B0-1 的 ``EvalRegistryCase`` 没有为「驳回捕获」这一种来源开专属列，
    折进 ``input_snapshot`` 是遵循它文档字符串定的口径：不是
    Dataset/Case 生命周期本身要求的字段,一律折进不透明快照,不为单一
    来源新增列）。

    幂等：按 ``(tenant_id, case_key, version=1)`` 查一次，存在就原地更新
    ``input_snapshot``/``tags``，不新增行——同一 decision 理论上只会被
    驳回一次,这里的幂等主要是防守（比如上层重试造成同一 decision_id 被
    调用两次），不依赖它作为正常路径。
    """
    legacy = EvalCaseRecord(
        tenant_id=tenant_id, domain="commerce", tags=["rejected"],
        decision_id=decision_id, rejected_reason=reason,
        input_snapshot=snapshot)
    session.add(legacy)

    case_key = rejection_case_key(decision_id)
    registry_snapshot = dict(snapshot)
    registry_snapshot["legacy_decision_id"] = decision_id
    registry_snapshot["legacy_rejected_reason"] = reason

    stmt = select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == tenant_id,
        EvalRegistryCase.case_key == case_key,
        EvalRegistryCase.version == 1)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        existing.input_snapshot = registry_snapshot
        existing.tags = ["rejected"]
        registry_case = existing
    else:
        registry_case = EvalRegistryCase(
            tenant_id=tenant_id, case_key=case_key, version=1,
            dataset_key=DATASET_KEY, source=SOURCE, domain="commerce",
            tags=["rejected"], input_snapshot=registry_snapshot,
            assertions=[], scoring_fn="", n_repeats=3, status="active")
        session.add(registry_case)

    await session.flush()
    return legacy, registry_case
