"""90 天 sim 定期回归（TASK 3B6-1，docs/phase3/batch3B-plan.md §8）。

复用既有 sim 入口 ``scripts/sim_90day_run.py``（F-25「90 天经营无人值守
跑」的同一条代码路径——``run_all``/``run_cart_recovery_days``/
``run_pricing_days``，不重新发明一遍跑法），对每次重跑的结果逐指标比较
against F-25 报告（``docs/phase2/evidence/2026-08-17-sim-90day-run.md``）
存档的基线数值，判定是否回退。

## 归属：为什么在 ``intelligence/eval_registry/`` 而不是 ``packs/commerce/``

这不是某一个 domain 的关注点——它同时覆盖 cart_recovery 与 pricing 两个
domain（未来场景库扩充后覆盖更多），比较逻辑（三态判据、基线管理）与
具体领域动力学无关，是"评测/回归"这一层的横切关注点，与
``eval_registry/regression.py``（3B2-2，B 层分数的历史回退检测）同类——
本模块是它在"C 层/端到端 sim 结果"这个数据源上的对应物，放在同一个包里
保持"回归检测都在这里找"的一致性，不散落进某个 domain pack。任务边界
明确"packs 只动 sim/场景与两处 held_out_ratio"，也印证了这层判断逻辑
不该塞进 packs。

## 基线：硬编码常量，不是新表

任务书明确"以 F-25 报告的关键指标为存档基线（硬编码常量+出处注释即可，
别造表）"。``SIM_BASELINE`` 下方每个数值都能在 F-25 证据文档 §4 结果表里
逐字核对——不新建表存历史，因为这不是一个会持续增长的分布（详见下一节），
是一个已经跑过、已经写进 docs/ 的定点快照。

## 三态判据：直接比较，不是统计推断（与 3B2-2 的关键差异）

``eval_registry/regression.py``（3B2-2）的基线是"历史多次 gate-passed
run 的分数分布"，候选值与 ``mean - k·std`` cutoff 比较——那是给"有内在
噪声的真实评测分数"设计的统计判据。这里不同：整条 sim 链路是**完全
确定性**的——``run_cart_recovery_days``/``run_pricing_days`` 用固定
``seed`` 驱动纯脚本化 Caller（``ScriptedRecoveryCaller``/
``ScriptedPricingCaller``），无 LLM、无网络、无墙钟依赖；同一 ``seed``
下重跑，只要底层领域代码没变，数字应该逐位重现（本模块开发期间实测
``python scripts/sim_90day_run.py --perturb`` 复现出与 F-25 文档表格完全
一致的数字，验证了这一点）。用统计分布去比较一个本质上是常量的东西没有
意义——n=1 的"分布"，均值就是那一个点、标准差恒为 0，cutoff 会退化成
"等于基线才算过、差一点都判回退"，这与直接比较基线本身没有区别，还平白
引入"std=0 除零/退化"这类假复杂度，因此本模块的判据是**直接比较**：

- **越低越差的指标**（``cumulative_profit_delta_cents``，每个 variant
  独立）：候选值严格低于基线（容一个可忽略的浮点误差 epsilon，防止
  跨平台浮点舍入误差造成假阳性，不是"回退容忍带"）→ ``regressed``；
  否则 ``no_regression``。
- **越高越差的指标**（``crash_count``/``invariant_violation_count``，
  基线恒为 0）：候选值 > 基线 → ``regressed``——与
  ``scripts/sim_90day_run.py::_final_gate`` 的硬断言判据一致（那里只能
  判"是否为 0"），本模块是它"能对比基线"的版本：指标定义未来若不再
  恒为 0，本模块仍然正确，``_final_gate`` 不会。
- 候选运行没有产出某个 variant，或该 variant 不在存档基线里（比如调用方
  传入的 ``domains``/``factors`` 与 F-25 存档的组合对不上）→
  ``not_comparable``——3B6-0 同款纪律：判不出来就诚实报判不出来，不能
  悄悄跳过当"没回退"。

聚合规则同 ``regression.py._aggregate``：任一 ``regressed`` → 整体
``regressed``；否则任一 ``not_comparable`` → 整体 ``not_comparable``；
否则 ``no_regression``。

``triggered_days``/``decisions_total`` 同样是确定性重放的一部分，F-25
也存档了，但它们不是"越高/越低越差"的质量指标——只反映"场景抽签序列
有没有变"（改动场景权重/日种子生成逻辑会改变它们，但改变本身不直接
等价于变差）。本模块仍对它们做精确匹配诊断，但结果放进
``SimRegressionReport.structural_drift``，不参与三态聚合——避免把"场景
生成逻辑被有意调整"误判成"回退"。

## Job 策略：全量跑，不做"轻量核对"降级（已实测）

任务书要求"job 默认只做基线比较报告级别的轻量核对还是全量跑，实测 sim
耗时后定"。实测（本机，Windows + Python 3.12，``.venv-test``）：

    python scripts/sim_90day_run.py --perturb
    耗时: 0.14s

（90 天 × 2 domain × 3 variant，含 ±50% 扰动，纯内存计算，无 I/O/网络/
数据库——与 F-25 证据文档 §3 实测耗时一致）。这个量级下"降级成轻量核对"
反而是不必要的复杂度：全量跑本身就比大多数单元测试快，没有理由为了
省 0.1 秒引入"job 只读某种历史快照做核对"这第二条代码路径（多一条路径
就多一处可能与"手动触发全量跑"那条路径长期漂移出不一致的判据）。因此
``run_sim_regression_tick`` 每轮都做**全量跑**。

周期选周级（``_TICK_INTERVAL_SEC = 604800``）而不是像
``divergence_job.py`` 那样日级——这不是成本敏感，是"定期回归"本身的
语义：sim 结果只在**代码变了**的时候才可能变化（全程确定性），比对
对象是"这个仓库的 sim 相关代码有没有退化"，不是需要分钟/小时级感知的
生产信号，日级巡检对这个目的而言是过度频繁而非不足。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from agent.scheduling import registry
try:
    from scripts.sim_90day_run import DomainRunResult, run_all
except ImportError:
    DomainRunResult = None  # type: ignore[assignment,misc]
    run_all = None  # type: ignore[assignment]

log = logging.getLogger("sim-regression")

# ---------------------------------------------------------------- 常量

STATUS_REGRESSED = "regressed"
STATUS_NO_REGRESSION = "no_regression"
STATUS_NOT_COMPARABLE = "not_comparable"

VALID_STATUSES = frozenset(
    {STATUS_REGRESSED, STATUS_NO_REGRESSION, STATUS_NOT_COMPARABLE})

#: 与 F-25 证据文档 §3「环境信息」一致的默认跑法——变更这些参数会让部分/
#: 全部 variant 落进 ``not_comparable``（见 ``_compare_variant``）。
BASELINE_DAYS = 90
BASELINE_SEED = 20260817
BASELINE_FACTORS: tuple[float, ...] = (0.5, 1.5)
BASELINE_DOMAINS: tuple[str, ...] = ("cart_recovery", "pricing")

#: 浮点误差容忍——不是"回退容忍带"，见模块 docstring「三态判据」一节。
_PROFIT_EPSILON = 1e-6


@dataclass(frozen=True)
class _Baseline:
    """F-25 证据文档 §4 结果表存档的单个 variant 基线（出处：
    docs/phase2/evidence/2026-08-17-sim-90day-run.md）。"""

    crash_count: int
    invariant_violation_count: int
    cumulative_profit_delta_cents: float
    triggered_days: int
    decisions_total: int


#: F-25 §4 结果表逐行转录。key 与 ``scripts.sim_90day_run.run_all`` 产出
#: 的 variant key 命名一致（``"<domain>"`` 为基线、``"<domain>@x<factor>"``
#: 为扰动变体）。
SIM_BASELINE: dict[str, _Baseline] = {
    "cart_recovery": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=1_529_200.0,
        triggered_days=65, decisions_total=715),
    "cart_recovery@x0.5": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=866_200.0,
        triggered_days=65, decisions_total=715),
    "cart_recovery@x1.5": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=2_388_750.0,
        triggered_days=65, decisions_total=715),
    "pricing": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=6_800_680.0,
        triggered_days=37, decisions_total=333),
    "pricing@x0.5": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=3_293_406.0,
        triggered_days=37, decisions_total=333),
    "pricing@x1.5": _Baseline(
        crash_count=0, invariant_violation_count=0,
        cumulative_profit_delta_cents=10_386_374.0,
        triggered_days=37, decisions_total=333),
}


class SimRegressionError(Exception):
    """本模块的用户可见错误基类。"""


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class SimMetricVerdict:
    """单个 variant × 单个质量指标的回退判定。``status`` 三态之一，见
    模块 docstring。"""

    variant: str
    metric: str
    status: str
    baseline_value: float | None
    candidate_value: float | None
    detail: str

    def to_dict(self) -> dict:
        return {
            "variant": self.variant, "metric": self.metric,
            "status": self.status, "baseline_value": self.baseline_value,
            "candidate_value": self.candidate_value, "detail": self.detail,
        }


@dataclass(frozen=True)
class StructuralDrift:
    """``triggered_days``/``decisions_total`` 的精确匹配诊断——不进三态
    判据（见模块 docstring「三态判据」一节末段）。"""

    variant: str
    metric: str
    baseline_value: int
    candidate_value: int
    matches: bool

    def to_dict(self) -> dict:
        return {
            "variant": self.variant, "metric": self.metric,
            "baseline_value": self.baseline_value,
            "candidate_value": self.candidate_value,
            "matches": self.matches,
        }


@dataclass(frozen=True)
class SimRegressionReport:
    status: str
    metrics: tuple[SimMetricVerdict, ...]
    structural_drift: tuple[StructuralDrift, ...]
    elapsed_seconds: float
    days: int
    seed: int
    generated_at: str

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "metrics": [m.to_dict() for m in self.metrics],
            "structural_drift": [d.to_dict() for d in self.structural_drift],
            "elapsed_seconds": self.elapsed_seconds,
            "days": self.days, "seed": self.seed,
            "generated_at": self.generated_at,
        }


# ---------------------------------------------------------------- 比较逻辑

def _compare_variant(variant: str, result: DomainRunResult
                     ) -> tuple[list[SimMetricVerdict], list[StructuralDrift]]:
    baseline = SIM_BASELINE.get(variant)
    if baseline is None:
        return [SimMetricVerdict(
            variant=variant, metric="*", status=STATUS_NOT_COMPARABLE,
            baseline_value=None, candidate_value=None,
            detail=f"no F-25 baseline recorded for variant {variant!r} "
                  "(sim was run with a domain/factor combination the "
                  "archived evidence does not cover)")], []

    verdicts: list[SimMetricVerdict] = []

    # 越高越差的两个指标。
    for metric, candidate in (
            ("crash_count", result.crash_count),
            ("invariant_violation_count", result.invariant_violation_count)):
        base = getattr(baseline, metric)
        if candidate > base:
            status = STATUS_REGRESSED
            detail = f"{candidate} > baseline {base} (F-25 archived)"
        else:
            status = STATUS_NO_REGRESSION
            detail = f"{candidate} <= baseline {base} (F-25 archived)"
        verdicts.append(SimMetricVerdict(
            variant=variant, metric=metric, status=status,
            baseline_value=float(base), candidate_value=float(candidate),
            detail=detail))

    # 越低越差的指标。
    base_profit = baseline.cumulative_profit_delta_cents
    candidate_profit = result.cumulative_profit_delta_cents
    if candidate_profit < base_profit - _PROFIT_EPSILON:
        status = STATUS_REGRESSED
        detail = (f"{candidate_profit!r} < baseline {base_profit!r} "
                  "(F-25 archived)")
    else:
        status = STATUS_NO_REGRESSION
        detail = (f"{candidate_profit!r} >= baseline {base_profit!r} "
                  "(F-25 archived)")
    verdicts.append(SimMetricVerdict(
        variant=variant, metric="cumulative_profit_delta_cents",
        status=status, baseline_value=base_profit,
        candidate_value=candidate_profit, detail=detail))

    drifts = [
        StructuralDrift(
            variant=variant, metric="triggered_days",
            baseline_value=baseline.triggered_days,
            candidate_value=result.triggered_days,
            matches=result.triggered_days == baseline.triggered_days),
        StructuralDrift(
            variant=variant, metric="decisions_total",
            baseline_value=baseline.decisions_total,
            candidate_value=result.decisions_total,
            matches=result.decisions_total == baseline.decisions_total),
    ]
    return verdicts, drifts


def _aggregate(verdicts: list[SimMetricVerdict]) -> str:
    statuses = {v.status for v in verdicts}
    if STATUS_REGRESSED in statuses:
        return STATUS_REGRESSED
    if STATUS_NOT_COMPARABLE in statuses:
        return STATUS_NOT_COMPARABLE
    return STATUS_NO_REGRESSION


# ---------------------------------------------------------------- 主入口

async def run_sim_regression(
        *, days: int = BASELINE_DAYS, seed: int = BASELINE_SEED,
        domains: tuple[str, ...] = BASELINE_DOMAINS,
        factors: tuple[float, ...] = BASELINE_FACTORS) -> SimRegressionReport:
    """跑一次 90 天 sim（复用 ``scripts.sim_90day_run.run_all``，与 F-25
    证据文档同一条代码路径），对每个 variant 逐指标比较存档基线，聚合成
    三态判定。默认参数与 F-25 存档跑法完全一致——手动触发路径直接调用
    本函数即可（不需要额外的"手动触发"包装：``run_sim_regression()`` 本身
    就是那个手动触发入口，``run_sim_regression_tick``/定时 job 只是在此
    基础上加了周期调用 + 日志分级）。
    """
    t0 = time.monotonic()
    results = await run_all(days, seed, list(domains), True, factors)
    elapsed = time.monotonic() - t0

    all_verdicts: list[SimMetricVerdict] = []
    all_drifts: list[StructuralDrift] = []
    for variant, result in results.items():
        verdicts, drifts = _compare_variant(variant, result)
        all_verdicts.extend(verdicts)
        all_drifts.extend(drifts)

    return SimRegressionReport(
        status=_aggregate(all_verdicts), metrics=tuple(all_verdicts),
        structural_drift=tuple(all_drifts), elapsed_seconds=elapsed,
        days=days, seed=seed,
        generated_at=datetime.now(timezone.utc).isoformat())


# ---------------------------------------------------------------- 定时任务

# 见模块 docstring「Job 策略」一节。
_TICK_INTERVAL_SEC = 604800  # 7 天


async def run_sim_regression_tick() -> SimRegressionReport:
    """一轮巡检：跑一次默认参数的全量回归比较，按结果分级打日志。不
    落库——本任务未获授权建新表（"别造表"），也没有既有表能装"一次 sim
    回归比较"这种和 EvalRegistry run/suite 概念都对不上的记录（sim 结果
    不是走 ``engine/eval/runner.py`` 产出的 ``EvalResult``）；返回值供
    调用方（未来批次要接持久化/告警时）直接使用。
    """
    report = await run_sim_regression()
    if report.status == STATUS_REGRESSED:
        log.warning("sim regression detected: %s", report.to_dict())
    elif report.status == STATUS_NOT_COMPARABLE:
        log.warning("sim regression not comparable: %s", report.to_dict())
    else:
        log.info("sim regression clean: status=%s elapsed=%.3fs days=%s "
                 "seed=%s", report.status, report.elapsed_seconds,
                 report.days, report.seed)
    return report


async def sim_regression_loop() -> None:
    """常驻循环：每 ``_TICK_INTERVAL_SEC`` 跑一轮
    ``run_sim_regression_tick()``。外层 try/except 是双保险——同
    ``guard_metrics_loop``/``eval_divergence_loop`` 的既有写法（单轮失败
    不该杀死整个循环）。"""
    interval = max(_TICK_INTERVAL_SEC, 1)
    while True:
        try:
            await run_sim_regression_tick()
        except Exception:  # noqa: BLE001
            log.exception("sim regression timer tick failed")
        await asyncio.sleep(interval)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4，先例见
    ``agent.intelligence.eval_registry.divergence_job``）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次；不要在别处重复
    调用——``registry.register`` 对重名 job 是 fail loud，不是幂等覆盖。
    """
    registry.register(registry.Job(
        name="sim_regression_timer", fn=sim_regression_loop,
        kind="background"))


register()
