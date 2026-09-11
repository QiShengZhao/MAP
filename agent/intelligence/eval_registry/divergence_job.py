"""Eval-prod 背离监控周报定时任务（三期批次 3B2-1，docs/phase3/
batch3B-plan.md §4 交付物 #2）。

``agent.intelligence.eval_registry.divergence.generate_and_persist_report``
是"给一个 suite 生成并落库一份周报"这个动作本身——本模块只负责"谁来按
什么周期对哪些 suite 调用它"，接线方式照
``app.scheduling.guard_metrics_job.py`` 先例：在自己包内建模块、顶层调
``registry.register(Job(...))``，不碰 ``scheduler.py`` 本体（见
``app.scheduling.registry`` 模块 docstring）。

## 节奏：每天巡检一次，不是"周报变日报"

``_TICK_INTERVAL_SEC = 86400``（每天一次）。这看起来和"周报"的字面周期
不一致，但两者不矛盾：``divergence.py`` 的 ``report_key`` 已经按 ISO
日历周分桶（同一周内重复调用是原地更新同一行，见
``EvalRegistryDivergenceReport`` 模块 docstring），所以"更频繁地检查"不
会让报告数量变多，只会让"这周的报告"更快地从"还没生成"变成"已生成"——
选每天巡检而不是精确对齐到每周一凌晨，是为了避免引入 cron 表达式解析/
时区对齐这类额外复杂度（本仓库定时任务清一色是"进程内 sleep(interval)
循环"，见 ``guard_metrics_loop``/``outcome_settler_loop``），代价是同一
周内最多产生 ~7 次幂等更新而不是 1 次——SQLite/Postgres 下一次
select-or-update 的开销可以忽略，不值得为了省这几次更新换一套调度机制。

## 为什么不做成 tick job（而是 background loop）

``registry.Job.kind="background"``：与 ``guard_metrics_timer``/
``outcome_settler_timer`` 同一选择——本任务要遍历全部租户 × 全部
suite，单次遍历的耗时/失败不该跟其它泳道的 tick job（比如未来别的批次
挂的用户可见延迟敏感任务）共享同一个调用栈/同一次 ``try/except``（见
``registry.py`` 模块 docstring 对 tick/background 两种语义的区分：tick
job 之间前一个抛异常会打断同一轮里排在后面的其它 job）。

## 多租户遍历

``eval_registry_suites`` 是多租户表（``tenant_id`` 列，无租户上下文
时是空字符串 ``""``，与全仓其它非 RLS 强制场景的既有惯例一致——真实
Postgres 部署下 RLS 会按会话的 ``app.tenant_id`` 再筛一层，见
``app/infra/db.py``）。本模块用 ``DISTINCT tenant_id`` 查询把"现在都有
哪些租户挂了 eval suite"枚举出来，逐租户逐 suite 生成报告——不能只查
``tenant_id=""`` 那一份，那样多租户部署下别的租户的 suite 永远收不到
周报。

## 失败隔离

单个 suite 报告生成失败（比如判定逻辑本身的 bug、DB 瞬时故障）不该打断
同一轮里其它 suite 的报告——与 ``guard_metrics_job.run_guard_metrics_
tick`` 对单个 target 失败的隔离哲学一致（局部失败不该扩散成全局失败）；
每个 suite 独立开一个 PLATFORM 会话（避免一个 suite 的失败事务污染下一
个 suite 的会话状态）。
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select

from agent.domain.eval_models import EvalRegistrySuite
from map_platform import db as db_mod
from map_platform.db_bindings import PLATFORM
from agent.intelligence.eval_registry import divergence as div
from agent.scheduling import registry

log = logging.getLogger("eval-divergence-timer")

# 见模块 docstring「节奏」一节。不是 config.py 的 Setting——本任务边界
# 不允许改 config.py（见任务交付纪律），这里就是一个进程内常量,与
# ``regression.py`` 的 ``DEFAULT_K``/``DEFAULT_MIN_BASELINE_SAMPLES`` 同样
# 是"模块自己的默认值,不经全局配置层"的既有先例。
_TICK_INTERVAL_SEC = 86400


async def _distinct_tenant_ids(session) -> list[str]:
    rows = (await session.scalars(
        select(EvalRegistrySuite.tenant_id).distinct())).all()
    return list(rows)


async def _suite_keys_for_tenant(session, tenant_id: str) -> list[str]:
    """该租户下所有出现过的 ``suite_key``（去重，跨版本）——与
    ``service.list_suites`` 的"每个 suite_key 只回最新版本一行"目的
    相同,这里更轻量,只要 key 集合,不需要整行。"""
    rows = (await session.scalars(
        select(EvalRegistrySuite.suite_key)
        .where(EvalRegistrySuite.tenant_id == tenant_id)
        .distinct())).all()
    return list(rows)


async def run_divergence_report_tick() -> int:
    """一轮巡检：对每个租户的每个 suite 各生成/更新一份本周报告。

    **已知缺口**：不像 ``guard_metrics_timer``/``outcome_settler_timer``
    那样有一个 ``settings.*_ENABLED`` 开关——本任务边界明确「不动
    config.py」（交付纪律），没有 Settings 字段可用；本函数因此**始终
    执行**（没有旁路开关）。这与"背离监控是 3C/3D 硬性准入条件"的定位
    是一致的默认态（不该被静默关掉），但确实缺一个运维紧急止血开关，
    真要临时停摆只能靠不 import 本模块（从 job_modules.py 摘掉这一行）
    或直接停调度进程，不如既有两个定时器那样有一个热配置项——见任务
    报告「遗留」一节，交由后续批次或专门给 config.py 加字段的评审会话
    补上。
    """
    processed = 0
    async with db_mod.session_for(PLATFORM) as db:
        tenant_ids = await _distinct_tenant_ids(db)
        for tenant_id in tenant_ids:
            suite_keys = await _suite_keys_for_tenant(db, tenant_id)
            for suite_key in suite_keys:
                try:
                    await div.generate_and_persist_report(
                        db, suite_key=suite_key, tenant_id=tenant_id)
                    processed += 1
                except Exception:  # noqa: BLE001 —— 单 suite 失败不该打断
                    # 同一轮里其它 suite 的报告生成（见模块 docstring
                    # 「失败隔离」）。
                    log.exception(
                        "divergence report generation failed tenant=%s "
                        "suite=%s", tenant_id, suite_key)
    return processed


async def eval_divergence_loop() -> None:
    """常驻循环：每 ``_TICK_INTERVAL_SEC`` 跑一轮
    ``run_divergence_report_tick()``。外层 try/except 是双保险——同
    ``guard_metrics_loop``/``outcome_settler_loop`` 的既有写法。"""
    interval = max(_TICK_INTERVAL_SEC, 1)
    while True:
        try:
            await run_divergence_report_tick()
        except Exception:  # noqa: BLE001
            log.exception("eval divergence report timer tick failed")
        await asyncio.sleep(interval)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次；不要在别处重复
    调用——``registry.register`` 对重名 job 是 fail loud，不是幂等覆盖。
    """
    registry.register(registry.Job(
        name="eval_divergence_report_timer", fn=eval_divergence_loop,
        kind="background"))


register()
