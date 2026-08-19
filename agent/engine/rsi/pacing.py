"""RSI 部署限速（plan.md §2.4.1 / D15——安全边界第 6 条的落地）。

> 自改进的部署速率必须绑定在环境反馈速率上。若改进上线快于环境能验证的
> 速度，复利的是噪声不是能力。

两条规则，都是硬闸不是建议：

1. **同一剧本两次部署间隔 ≥ interval_factor × (activation_lag +
   observation_window)**。规划写的是 2×observation_window；这里用
   settle 全程（含 activation_lag）做基数——效果要到 settle 时点才可判，
   比规划下限只严不松。``interval_factor`` 构造期强制 ≥ 2，不接受更松的
   配置：这张表本身属于 L-X（``ProtectedResource.PACING_RULES``），RSI
   对它只读。
2. **同一 env 全平台 7 天滚动窗内部署总数 ≤ weekly_cap**。

``env`` 隔离贯穿：sim 的部署史不占 prod 的配额，反之亦然——仿真的意义
就是把反馈从「天」压到「分钟」，用 prod 的节律去卡 sim 是自缚；但 sim
自己的 now 必须来自虚拟时钟，不是墙上钟。

违规**抛异常**（``PacingViolation``，属 ``RSIPermissionError`` 族）而非
静默返回：正常的调度方应当先查限速再发起 apply，走到这里还撞闸说明
上游纪律已经失守，必须响。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from agent.engine.contracts import ContractError, Playbook
from agent.engine.rsi.guard import RSIPermissionError

_WEEK = timedelta(days=7)


class PacingViolation(RSIPermissionError):
    """部署速率超过环境反馈速率允许的上限。"""


@dataclass(frozen=True)
class PacingPolicy:
    """限速参数。L-X 只读——RSI 不得修改自己的限速。"""

    weekly_cap: int
    interval_factor: float = 2.0

    def __post_init__(self) -> None:
        if self.weekly_cap < 1:
            raise ContractError("weekly_cap must be >= 1")
        if self.interval_factor < 2.0:
            raise ContractError(
                "interval_factor must be >= 2 (plan.md D15 floor); "
                "a looser pacing than the plan's is not a valid config")


@dataclass(frozen=True)
class DeploymentRecord:
    """一次自改进部署的最小审计记录。

    ``level``/``change_summary`` 是可选的审计元数据（供持久化层落库用，
    如 ``agent.engine.rsi.deployment_history.DeploymentHistoryRepo`` 的
    SQLAlchemy 实现要落进 ``rsi_deployment_records`` 表的 level/摘要列）——
    ``assert_pacing_allows`` 的两条规则都只读 ``playbook_id``/``env``/
    ``deployed_at``，不依赖这两个字段，留空不影响限速判定本身。
    """

    playbook_id: str
    env: str
    deployed_at: datetime
    tenant_id: str = ""
    level: str = ""
    change_summary: str = ""


@dataclass(frozen=True)
class PacingContext:
    """apply 时点的限速判定上下文。

    ``now`` 由调用方注入——sim 传虚拟时钟，prod 传真实时钟；引擎不自己
    看表，否则 sim 的「90 天后」永远走不到。
    """

    policy: PacingPolicy
    now: datetime
    env: str
    history: tuple[DeploymentRecord, ...] = ()


def min_redeploy_interval_seconds(playbook: Playbook,
                                  policy: PacingPolicy) -> int:
    return int(policy.interval_factor * playbook.settle_offset_seconds)


def assert_pacing_allows(playbook: Playbook, ctx: PacingContext) -> None:
    """两条规则任一违反即抛 ``PacingViolation``。"""
    relevant = [r for r in ctx.history if r.env == ctx.env]

    # 规则 1：同一剧本的重部署间隔
    interval = min_redeploy_interval_seconds(playbook, ctx.policy)
    for record in relevant:
        if record.playbook_id != playbook.id:
            continue
        elapsed = (ctx.now - record.deployed_at).total_seconds()
        if elapsed < interval:
            raise PacingViolation(
                f"playbook {playbook.id!r} was deployed "
                f"{int(elapsed)}s ago in env {ctx.env!r}; minimum redeploy "
                f"interval is {interval}s (= {ctx.policy.interval_factor} x "
                f"settle window). Deploying faster than the environment can "
                f"validate compounds noise, not capability")

    # 规则 2：同 env 全平台 7 天滚动窗硬上限
    recent = [r for r in relevant if ctx.now - r.deployed_at <= _WEEK]
    if len(recent) >= ctx.policy.weekly_cap:
        raise PacingViolation(
            f"weekly self-improve deployment cap reached in env "
            f"{ctx.env!r}: {len(recent)}/{ctx.policy.weekly_cap} in the "
            f"trailing 7 days")
