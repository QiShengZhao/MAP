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

from thor.domain.models import AgentDecision
from thor.engine.contracts import SignalSpec


class ResolverError(Exception):
    """取数失败：结算器据此转 ``inconclusive`` 并计入重试上限（不是硬故障，
    是「现在这一刻这个信号取不到」的运行时状况，预期会发生）。"""


class ResolverPendingError(ResolverError):
    """Missing/denied/unavailable owner state cannot become a terminal verdict."""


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


class RegisteredOutcomeResolver:
    """Resolve by the decision's application through its live registry binding."""

    domain = "*"
    requires_observation = True

    async def registered_scopes(self):
        from thor.connectors.bridge import get_signal_bridge
        return await get_signal_bridge().registered_scopes()

    async def observe(self, decision: AgentDecision, *, now: datetime) -> ResolvedSignal:
        from thor.connectors.bridge import ConnectorUnavailable, get_signal_bridge
        from thor.connectors.contracts import SIGNAL_NAMES
        if decision.expected_signal not in SIGNAL_NAMES or not decision.application_id:
            raise ResolverPendingError("application or signal is not registered")
        try:
            values = await get_signal_bridge().signals(tenant_id=decision.tenant_id,
                env=decision.env, application_id=decision.application_id, now=now)
            return ResolvedSignal(value=values[decision.expected_signal])
        except ConnectorUnavailable:
            raise ResolverPendingError("registered observation unavailable") from None


def default_resolvers() -> dict[str, OutcomeResolver]:
    """The bridge discovers registrations; no legacy application feed is imported."""
    return {"*": RegisteredOutcomeResolver()}
