"""PG 明细表清理任务（三期批次 3A6-2，ADR-21「分层保留」的 PG 一侧落地）。

== 红线（写在最前面，逐字节遵守，见 ADR-21「红线表清单」）===============

本模块**永远不纳管**任何交易/资金/审计类表——订单（orders/order_items/
order_operations/...）、支付（payment_channels/processed_webhook_events/
...）、账本（seller_ledger_entries/seller_payouts/customer_store_credits/
...）、审计（erp_audit_events/...）一律不得出现在 ``RETENTION_TABLES``
里。这不是靠 code review 才能守住的口头约定——``RetentionRule.__post_init__``
是运行时硬闸：任何人往 ``RETENTION_TABLES`` 加一条表名命中
``_DENYLIST_KEYWORDS`` 的规则，模块 **import 时**就会 ``AssertionError``
拒绝启动，不是等清理任务真的跑起来删错数据才发现。这条硬闸本身也是「去
约束/加枚举后判据静默做错事」教训的对策（见项目记忆 `map-phase2-batchB-
state.md`）：宁可让关键字表拒绝一个本来无害的表名（假阳性，人工加白名单
覆盖不了——本模块故意不提供绕过硬闸的后门，撞了红线就该回去重新想这张表
是否真的该被清理，而不是找一个办法绕过检查），也不允许放过一张真正的
红线表。

== 默认关闭 ==============================================================

``settings.RETENTION_SWEEPER_ENABLED`` 默认 ``False``（见 app/config.py
lane P 段）。删除类后台任务默认关是纪律，不是保守走过场——与
``app.eventbus.event_archiver.EVENT_ARCHIVER_ENABLED`` 默认关的理由不同
（那边是"等 3A2 会话的 kafka 栈验证通过"，是时序问题，迟早要打开）：本模块
默认关是因为它会真删数据，開錯了没有 undo，"先跑起来再说"在这里不是可以
用的策略。

== 首批纳管范围：只有 run_events ==========================================

``app.domain.models.RunEvent``——Agent Runtime 的原始事件流水（type +
payload 逐条追加，无业务主键、不可变、按 run_id/seq 排序）。为什么它
"明确安全"：

1. 不是财务/交易记录——它是执行过程的调试/可观测性明细，run 级结论已经
   固化在 ``Run``（status/usage/error）与更高层的 ``AgentDecision``/
   ``AgentTrajectory``（三期批次 3A 起接线，见 ``agent.intelligence.
   lineage``）里，run_events 本身丢了不影响任何业务状态、账目、合规判定。
2. 保留窗口对齐 Doris ``fact_trajectory_steps``/``fact_model_calls`` 等
   明细事实表的「明细热 90 天」口径（plan.md §7.2，见
   ``backend/analytics/ddl/002_fact_tables.sql`` 顶部注释）——PG 侧的原始
   明细没有理由比它在 Doris 里的分析副本活得更久，两边同一个数字，不是
   本模块另起的裁定。

首批**只**这一张表，不是遗漏，是刻意的窄启动——run_events 的行为已经过
本模块红线硬闸 + 测试验证，后续要新增表（比如未来的
``AnalyticsEvent``/``ShopSearchQuery`` 这类同属"明细可重推导"性质的表）
应该走同一条 ``RetentionRule`` 声明路径，逐张表单独过一次"是否命中红线"
的判断，不能因为"这张表看起来也是日志"就批量加入。

== 批量删除的语义 ==========================================================

按 ``(cutoff_ts, batch_size)`` 分批删——``DELETE ... WHERE id IN (SELECT id
FROM t WHERE ts < cutoff ORDER BY ts LIMIT batch_size)``，每批独立
``commit()``。这是刻意避免的两个反模式：

- **不用单条 ``DELETE ... WHERE ts < cutoff`` 不分批**：PG 的 ``DELETE``
  会在整个事务期间持有被删行的行锁，过期数据量一大（比如某次 sweeper 长期
  关闭后堆积了几十万行），单个大事务会长时间阻塞同表的其它写入/读一致性
  快照，是本模块要避免的"长事务"。
- **不用 in-Python 逐行删**：那是把批量操作降级成 N 次往返，性能和本模块
  要解决的问题（清理跑不完）背道而驰。

``DEFAULT_MAX_BATCHES_PER_TICK`` 是第二层保护：单次 tick 最多跑这么多批
就停手，把剩余的过期数据留给下一轮 tick 继续删——防止某张表堆积量太大时,
一次 tick 陷进"删不完"的长循环，顶爆这一轮后台任务的运行时长（与
``app.eventbus.event_archiver`` 的"攒批打满就 flush，不等一次性处理完"
是同一个"别把一轮吃满"的纪律，不是抄它但精神一致）。

== 审计怎么落 ==============================================================

任务边界不允许本次改动碰 ``domain/`` 或 alembic——既不能新建一张审计表，
也不能往 ``app.domain.lineage_models.EdgeType``（H8 冻结枚举，值允许追加
但改枚举的文件权限本次没有）追加新的 edge_type。因此本模块的审计落点是
**结构化日志**（``logging.getLogger("governance.retention")``，字段：
table/deleted/batches/cutoff/retention_days），不是数据库行——这是在当前
文件边界下的**明确选择**，不是遗漏，已知代价是不能用 SQL 直接查"这张表
历史上删过多少次/删了哪些行"，只能查日志聚合系统。ADR-21「未决问题」一节
记录了后续把这份审计落成一张真表（或扩展 lineage_edges 枚举）需要的权限
（能碰 domain/ + alembic 的批次）。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from thor.domain.models import RunEvent
from thor_platform import db as db_mod
from thor_platform.db_bindings import PLATFORM
from thor.scheduling import registry

log = logging.getLogger("governance.retention")

# 运行时硬闸的关键字清单——覆盖表名里能透出"这是交易/资金/审计表"的语义
# 线索。宁可关键字过宽误伤（有一张无辜的表因为名字含 "order" 之类被拒绝，
# 需要人工核实改名/显式讨论），也不用精确表名清单（清单会漏，新表加进来
# 时没人记得回来对照红线）。
_DENYLIST_KEYWORDS: tuple[str, ...] = (
    "order", "payment", "invoice", "ledger", "payout", "refund", "billing",
    "audit", "transaction", "charge", "credit", "coupon", "tax", "shipment",
    "settlement", "reward", "outcome", "seller",
)


class RetentionDenylistViolation(AssertionError):
    """候选表命中红线关键字——拒绝纳管，见模块 docstring「红线」一节。"""


@dataclass(frozen=True)
class RetentionRule:
    """一张表的保留窗口配置。

    ``model``：SQLAlchemy ORM 类，必须有 ``id`` 主键列与
    ``timestamp_column`` 指名的时间列。``db_binding``：
    ``app.infra.db_bindings`` 的逻辑库常量，决定 sweep 用哪个
    ``session_for(...)``。
    """

    table_name: str
    model: type
    timestamp_column: str
    retention_days: int
    db_binding: str
    description: str

    def __post_init__(self) -> None:
        lowered = self.table_name.lower()
        hit = next((kw for kw in _DENYLIST_KEYWORDS if kw in lowered), None)
        if hit is not None:
            raise RetentionDenylistViolation(
                f"RetentionRule({self.table_name!r}) rejected at import "
                f"time: table name contains denylisted keyword {hit!r} — "
                "交易/资金/审计表一律不得纳管清理任务（见 "
                "agent.intelligence.governance.retention 模块 docstring "
                "红线一节）。如果这张表确实不是红线表只是名字撞了关键字，"
                "在这里显式讨论并调整关键字清单，不要绕过硬闸。")
        if self.retention_days <= 0:
            raise ValueError(
                f"RetentionRule({self.table_name!r}).retention_days must "
                f"be positive, got {self.retention_days!r}")


RETENTION_TABLES: tuple[RetentionRule, ...] = (
    RetentionRule(
        table_name="run_events",
        model=RunEvent,
        timestamp_column="created_at",
        retention_days=90,
        db_binding=PLATFORM,
        description=(
            "Agent Runtime 原始事件流水，明细可重新推导（run/decision/"
            "trajectory 已固化业务结论），对齐 Doris fact_trajectory_steps"
            "/fact_model_calls 明细事实 90 天窗口（plan.md §7.2）"),
    ),
)

# 单批删除行数上限——见模块 docstring「批量删除的语义」。
DEFAULT_BATCH_SIZE = 500
# 单次 tick 最多跑多少批，防止一轮 tick 陷进长循环。
DEFAULT_MAX_BATCHES_PER_TICK = 20


@dataclass(frozen=True)
class SweepResult:
    """一张表一次 sweep 的结果——审计日志的结构化来源，也是测试断言的对象。"""

    table_name: str
    deleted: int
    batches: int
    cutoff: datetime
    retention_days: int


async def _delete_one_batch(session, rule: RetentionRule, cutoff: datetime,
                             batch_size: int) -> int:
    ts_col = getattr(rule.model, rule.timestamp_column)
    id_col = rule.model.id
    subq = (select(id_col).where(ts_col < cutoff)
            .order_by(ts_col).limit(batch_size))
    stmt = delete(rule.model).where(id_col.in_(subq))
    result = await session.execute(stmt)
    await session.commit()
    return result.rowcount or 0


async def sweep_table(
        rule: RetentionRule, *, now: datetime | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_batches: int = DEFAULT_MAX_BATCHES_PER_TICK,
        session=None) -> SweepResult:
    """清理一张表里早于 ``retention_days`` 的行,分批删、每批独立 commit。

    ``session``：测试注入用——传入一个已经打开的会话时,本函数不再自己开
    ``session_for(rule.db_binding)``（也就不会在函数内部提交/关闭它,调用方
    负责）,方便测试在同一个事务夹具里造数据、调用、断言。生产路径
    （``run_retention_sweep``）不传,内部按 ``rule.db_binding`` 自己开关。
    """
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=rule.retention_days)
    total = 0
    batches = 0

    async def _run(sess) -> None:
        nonlocal total, batches
        for _ in range(max_batches):
            deleted = await _delete_one_batch(sess, rule, cutoff, batch_size)
            batches += 1
            total += deleted
            if deleted < batch_size:
                break

    if session is not None:
        await _run(session)
    else:
        async with db_mod.session_for(rule.db_binding) as sess:
            await _run(sess)

    result = SweepResult(table_name=rule.table_name, deleted=total,
                         batches=batches, cutoff=cutoff,
                         retention_days=rule.retention_days)
    log.info(
        "governance.retention.sweep table=%s deleted=%d batches=%d "
        "cutoff=%s retention_days=%d",
        result.table_name, result.deleted, result.batches,
        result.cutoff.isoformat(), result.retention_days)
    return result


async def run_retention_sweep() -> list[SweepResult]:
    """一轮清理：对 ``RETENTION_TABLES`` 逐表 sweep。

    ``settings.RETENTION_SWEEPER_ENABLED`` 关闭时立即返回空列表——不碰任何
    表、不开任何会话（"关掉就是真关掉",同 event_archiver/guard_metrics 的
    既有纪律)。单表失败不打断其它表（失败隔离,同
    eval_registry.divergence_job 的既有先例)。
    """
    from thor_platform.config import settings
    if not settings.RETENTION_SWEEPER_ENABLED:
        return []
    results: list[SweepResult] = []
    for rule in RETENTION_TABLES:
        try:
            results.append(await sweep_table(rule))
        except Exception:  # noqa: BLE001 — 单表失败不该打断其它表
            log.exception(
                "governance.retention.sweep_failed table=%s", rule.table_name)
    return results


async def retention_sweeper_loop() -> None:
    """常驻循环：flag 关闭时每轮立即返回、原地空转；打开后按
    ``RETENTION_SWEEPER_INTERVAL_SEC`` 周期跑一轮 sweep。外层 try/except
    是双保险，同 ``guard_metrics_loop``/``outcome_settler_loop`` 既有写法。
    """
    from thor_platform.config import settings
    while True:
        try:
            await run_retention_sweep()
        except Exception:  # noqa: BLE001
            log.exception("governance.retention loop tick failed")
        interval = max(settings.RETENTION_SWEEPER_INTERVAL_SEC, 1)
        await asyncio.sleep(interval)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次。"""
    registry.register(registry.Job(
        name="retention_sweeper_timer", fn=retention_sweeper_loop,
        kind="background"))


register()
