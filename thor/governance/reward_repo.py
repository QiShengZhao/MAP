"""RewardSpec（``app.domain.reward_models``）的持久化操作面（3B3-1）。

配对关系与 ``app.infra.eval_registry_repo`` 之于 ``app.domain.eval_models``
相同：domain 侧只放 ORM 定义 + 构造期校验 + 纯函数模板工厂，会话相关的
操作放这里。本模块只有一个函数——``apply_reward_update``——因为
RewardSpec 与 Eval 的 Suite 不同：**没有"普通版本内容"这个子集**，任何
一次新增版本都是"改优化目标"，所以不像 ``eval_registry_repo`` 那样区分
"创建版本"（``create_suite_version``，不需要审批）与"改阈值"
（``apply_threshold_update``，需要审批）两个函数——这里只有一个函数，
从第一行起就强制 ``RewardApprovalCredential``（ADR-10）。

不接线到 ``agent.engine.*``：本模块只接收/返回原始值（str/float/dict/
list）与 ``datetime``，不导入 engine 层任何类型——与
``eval_registry_repo`` 同样的边界（engine/ 与 domain+infra/ 互不
import）。把 RewardSpec 行组装成消费方（3B3-2 Reward 计算窄通路,不在本
任务范围）需要的运行时对象，是那条窄通路自己的接线工作。
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.reward_models import (RewardApprovalCredential,
                                      RewardApprovalError, RewardRegistryError,
                                      RewardSpec, VALID_REWARD_KINDS,
                                      validate_expr_terms_consistency)


async def apply_reward_update(
        session: AsyncSession, *, spec_key: str,
        credential: RewardApprovalCredential | None, kind: str,
        objective_expr: str, terms: list[dict] | None = None,
        tenant_id: str = "", description: str = "",
        created_by: str = "") -> RewardSpec:
    """新增一个 RewardSpec 版本（append-only）——改 RewardSpec 的唯一合法入口。

    没有 ``credential`` 直接拒绝，不静默拒绝、不静默降级（ADR-10：改
    reward 定义＝改优化目标，必须人审，对应
    ``agent.engine.rsi.guard.ProtectedResource.REWARD_SPEC``）。本模块不
    提供任何其它写入 ``reward_specs`` 的函数,绕不开这条闸。

    版本号在 ``(tenant_id, spec_key)`` 范围内自动取"当前最大版本 + 1"
    并**插入新行**，不修改任何既有行——这就是"升版不改历史版本"这条
    约束的物理实现方式，不需要额外的锁定逻辑（与
    ``eval_registry_repo.create_suite_version`` 的 append-only 精神
    相同）。

    ``kind`` 必须落在 ``VALID_REWARD_KINDS``（§13 八种 Reward 类型）里，
    否则构造期直接 ``RewardRegistryError``——防止拼写错误的 kind 悄悄
    落库成为事实上的"新类型"。

    ``objective_expr``/``terms`` 一致性校验（3B3-3）在版本号解析、插入
    之前执行——``validate_expr_terms_consistency`` 不一致时抛
    ``RewardRegistryError``，这一版直接不落库（与 ``kind`` 校验同一时机
    原则：构造期拦，不是运行期才发现两份表达已经说了不同的话）。
    """
    if credential is None:
        raise RewardApprovalError(
            "changing RewardSpec requires an approved "
            "RewardApprovalCredential (L-X review path, ADR-10); refusing "
            "direct write")
    if kind not in VALID_REWARD_KINDS:
        raise RewardRegistryError(
            f"reward spec kind {kind!r} is not one of {sorted(VALID_REWARD_KINDS)}")
    validate_expr_terms_consistency(objective_expr, terms)

    stmt = select(func.max(RewardSpec.version)).where(
        RewardSpec.tenant_id == tenant_id, RewardSpec.spec_key == spec_key)
    current_max = (await session.execute(stmt)).scalar()
    next_version = (current_max or 0) + 1

    spec = RewardSpec(
        tenant_id=tenant_id, spec_key=spec_key, version=next_version,
        kind=kind, objective_expr=objective_expr,
        terms=[dict(t) for t in (terms or [])], description=description,
        created_by=created_by, approved_by=credential.approved_by,
        approved_at=credential.approved_at,
        approval_reason=credential.reason,
        proposal_ref=credential.proposal_ref)
    session.add(spec)
    await session.flush()
    return spec
