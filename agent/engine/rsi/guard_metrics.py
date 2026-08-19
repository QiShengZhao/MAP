"""守护指标与自动回滚判定（plan.md §2.4.2 三重防护第 1 条）。

RSI 在机器速度下会找到 KPI 的退化解（为 7 日毛利全面涨价、杀死长期需求）。
守护指标是对着这个失败模式设的闸：**除 KPI 外声明一组不得劣化的指标**
（转化率、复购率、退款率、NPS…），任一劣化超阈即回滚该次自改进。

设计要点：

- **声明属于 domain，判定属于引擎**。哪些信号做守护、容忍多大劣化，
  是领域知识；「劣化即回滚」的判定逻辑域无关。
- **缺数据 fail loud**。守护信号取不到值时抛错，绝不当「没劣化」处理——
  一条取不到数的守护指标是失效的护栏，失效的护栏必须被看见
  （与 ``contracts.Expr`` 拒绝静默缺变量同一条哲学）。
- **一条劣化就回滚**，不做加权综合。守护指标不是打分项，是红线；
  红线之间不存在「这条超了但那条很好所以扯平」。
- 回滚目标就是 ``ApplyResult.old_playbook``——apply 流程强制携带回滚位，
  这里只产出判定，不执行写库（执行在 domain/结算侧）。

出口指标（plan.md §6）：守护指标回滚生效 100%，须有测试。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from agent.engine.contracts import ContractError, Direction


@dataclass(frozen=True)
class GuardMetric:
    """一条守护指标：``healthy_direction`` 是健康方向，反向移动即劣化。

    ``max_degradation`` 是允许的**劣化绝对量**（与信号同量纲）；0 表示
    零容忍。KPI 本身不要声明成守护指标——KPI 是要优化的对象，守护指标
    是优化不得伤及的对象，两者混在一起会让回滚判定追着优化目标跑。
    """

    signal: str
    healthy_direction: Direction
    max_degradation: float

    def __post_init__(self) -> None:
        if self.healthy_direction not in ("up", "down"):
            raise ContractError(
                f"guard metric {self.signal!r}: healthy_direction must be "
                f"'up' or 'down', got {self.healthy_direction!r}")
        if self.max_degradation < 0:
            raise ContractError(
                f"guard metric {self.signal!r}: max_degradation must be >= 0")


@dataclass(frozen=True)
class GuardBreach:
    signal: str
    baseline: float
    current: float
    degradation: float
    allowed: float


@dataclass(frozen=True)
class GuardVerdict:
    breaches: tuple[GuardBreach, ...]
    checked: int

    @property
    def must_roll_back(self) -> bool:
        return bool(self.breaches)


def evaluate_guard_metrics(metrics: Sequence[GuardMetric], *,
                           baseline: Mapping[str, float],
                           current: Mapping[str, float]) -> GuardVerdict:
    """对照部署前基线评估当前值；任一守护指标劣化超阈 → 必须回滚。

    ``metrics`` 为空直接拒绝：没有守护指标的自改进部署等于没上闸——
    这不是「宽松配置」，是配置错误。
    """
    if not metrics:
        raise ContractError(
            "at least one guard metric is required — a self-improve "
            "deployment without guard metrics is unguarded, not lenient")

    breaches: list[GuardBreach] = []
    for metric in metrics:
        if metric.signal not in baseline or metric.signal not in current:
            missing = [k for k in ("baseline", "current")
                       if metric.signal not in
                       (baseline if k == "baseline" else current)]
            raise ContractError(
                f"guard metric {metric.signal!r} has no {'/'.join(missing)} "
                f"value — an unmeasurable guard is a dead guard and must "
                f"not pass silently")
        base = baseline[metric.signal]
        cur = current[metric.signal]
        degradation = (base - cur if metric.healthy_direction == "up"
                       else cur - base)
        if degradation > metric.max_degradation:
            breaches.append(GuardBreach(
                signal=metric.signal, baseline=base, current=cur,
                degradation=degradation, allowed=metric.max_degradation))
    return GuardVerdict(breaches=tuple(breaches), checked=len(metrics))
