"""Outcome Resolver：per-domain 的「观测值怎么取」。

结算器本身域无关——它只知道「到期了，去问这个 domain 的 Resolver 现在这个
信号是多少」。真正知道怎么取数（读哪张表/哪个滚动窗/哪个缓存）的知识全部
封在各 domain 的 Resolver 实现里，新增一个 domain 只需要多注册一个
Resolver，不用碰 ``settler.py`` 的判定逻辑——与 ``engine/contracts.py`` 的
Domain Pack 六件套是同一个「加 domain = 0 行核心改动」的设计目标。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from agent.domain.models import AgentDecision
from agent.engine.contracts import SignalSpec


class ResolverError(Exception):
    """取数失败：结算器据此转 ``inconclusive`` 并计入重试上限（不是硬故障，
    是「现在这一刻这个信号取不到」的运行时状况，预期会发生）。"""


@dataclass(frozen=True)
class ResolvedSignal:
    """一次成功取数的结果：观测值 + 用于判断噪声阈值的信号契约（可为空——
    未在任何 Domain Pack 里声明契约的信号，退化为「无噪声模型」处理，
    即内部事实的语义，见 ``SignalSpec.is_detectable`` 的默认行为）。
    """

    value: float
    spec: SignalSpec | None = None


@runtime_checkable
class OutcomeResolver(Protocol):
    """一个 domain 的观测值取数器。"""

    domain: str

    async def observe(self, decision: AgentDecision, *,
                      now: datetime) -> ResolvedSignal:
        """返回 ``decision.expected_signal`` 在调用时刻的观测值。

        取不到（未知信号 / 底层依赖异常 / env 当前不支持）一律抛
        ``ResolverError``——不返回 None、不静默给 0，那两种都会被结算器当
        成「真实观测到 0」，污染 verdict 判定。
        """
        ...


class CommerceOutcomeResolver:
    """commerce 域实现：读 ``EventSignalFeed`` 的滚动窗聚合。

    **已知局限（如实记录，不假装齐全）**：

    1. ``EventSignalFeed`` 只覆盖三个租户级聚合信号（refunded_cents /
       cancel_count / price_changes），且窗口固定（7d / 1d，见
       ``event_signal_feed.py`` 的 ``_WINDOW``/``_SHORT``）——不支持
       entity 级信号（比如某一个 SKU 的退款额）。``AgentDecision`` 有
       ``entity_id``，理论上剧本可能想测量「这一个 SKU 的效果」，但目前
       取不到，只能取到「这个租户在窗口内的总量」。真正要按 entity 归因
       需要接 Doris 的 fact 表（3A2）或给 EventSignalFeed 加维度，这是本
       任务交付时的已知缺口，不是本任务范围（窄通路）。
    2. ``EventSignalFeed`` 是**进程内单例、内存态**，没有持久化历史：
       ``signals()`` 返回的是「调用那一刻」的滚动窗聚合，不是「settle_at
       那一刻」的精确快照——如果结算 tick 比 settle_at 晚了几分钟（正常
       调度延迟），取到的窗口会比理论窗口略靠后一点点。三个信号的窗口
       本身是天级/周级，分钟级调度延迟造成的偏移可忽略。
    3. 只反映**真实生产 ERP outbox 事件**：sim 环境的仿真事件不经过这条
       通道（``contracts.Environment.inject()`` 是仿真世界自己的事件源，
       两者不通）。所以本 Resolver 显式只服务 ``env == "prod"`` 的决策；
       sim 决策目前没有对应的观测源，交由结算器判 ``inconclusive`` 而不是
       伪造一个「看似有效」的观测值。
    4. 进程重启后 ``EventSignalFeed`` 的滚动窗要重新积累（游标从头开始
       poll），重启后一段时间内的观测值会偏低，直到窗口重新填满。
    """

    domain = "commerce"

    def __init__(self, feed=None):
        # 延迟 import + 延迟解析单例：resolvers.py 不应该在 import 期就
        # 绑死 event_signal_feed 的全局单例，测试要能注入独立实例。
        from MAPstore.packs.commerce.event_signal_feed import (build_event_signals,
                                                           get_event_signal_feed)
        self._feed = feed if feed is not None else get_event_signal_feed()
        self._specs: dict[str, SignalSpec] = {
            s.name: s for s in build_event_signals()}

    async def observe(self, decision: AgentDecision, *,
                      now: datetime) -> ResolvedSignal:
        if decision.env != "prod":
            raise ResolverError(
                f"commerce resolver 只支持 env='prod'，决策 {decision.id} "
                f"env={decision.env!r}——EventSignalFeed 不反映仿真事件")
        signal_name = decision.expected_signal
        spec = self._specs.get(signal_name)
        if spec is None:
            raise ResolverError(
                f"unknown commerce signal {signal_name!r} for decision "
                f"{decision.id}——不在 event_signal_feed.build_event_signals() "
                "声明范围内，本窄通路无法取数")
        values = self._feed.signals(decision.tenant_id, now=now)
        if signal_name not in values:
            raise ResolverError(
                f"signal {signal_name!r} not present in feed output "
                f"for tenant {decision.tenant_id!r}")
        return ResolvedSignal(value=float(values[signal_name]), spec=spec)


def default_resolvers() -> dict[str, OutcomeResolver]:
    """默认注册表：domain 名 → Resolver 实例。settler 的 ``register()``
    与测试都用它取「生产环境该用的那一套」；测试要注入 fake resolver 时
    自己构造 dict，不经过这个函数。"""
    return {"commerce": CommerceOutcomeResolver()}
