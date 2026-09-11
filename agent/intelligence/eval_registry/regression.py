"""回归基线库：gate 通过分数入库为基线 / 显著回退检测（三期批次 3B2-2，
docs/phase3/batch3B-plan.md §4）。

**不在本任务范围**：3B2-1 Eval-prod 背离监控（suite 分数 vs 生产结算
verdict 的相关性）——那个订阅 ``decision.settled``，等 H2；本模块只做
"新分数相对历史 gate 通过分数的统计显著回退"，两者判的是完全不同的东西
（背离监控比的是 eval 分数与生产结果是否脱钩；本模块比的是 eval 分数
自己的历史轨迹是否突然变差）。

## 基线取数方案：不建新表

基线定义直接是 ``eval_registry_runs`` 里该 ``suite_key``（跨版本聚合，
与 ``eval_registry_repo.list_runs``/``service.gate_status`` 现有的聚合口径
一致——它们也是按 ``suite_key`` 而非某一具体 ``suite_id`` 版本行去聚合
历史 run）中 ``gate_passed IS TRUE`` 的那些行的三率列
（``pass_rate``/``visible_pass_rate``/``held_out_pass_rate``）。这是一条
纯查询派生，不需要任何新表：

- 「基线」在语义上就是"过去被判定为合格的分数分布"，``gate_passed`` 列
  已经精确表达了"合格"这个条件，不需要另建一张"基线快照表"去重复这个
  判断一次。
- 三率各自独立做基线（而不是把三率打包存成一份"基线记录"）：一次 run
  某一率是 ``None``（3B6-0 语义：样本不足，不是 0/1）不该连累另外两个
  率一起被排除出基线——``eval_registry_runs`` 现有的列结构（三列独立、
  各自可空）已经天然支持这种独立性，新建一张表反而要么重复这个结构
  （没有必要），要么把三率合并存成一个复合基线值（丢失独立性，违反
  3B6-0）。
- 「防后续数据订正漂移」（论证必须建表的唯一场景，见 batch3B-plan.md
  §4 设计约束）在这里不成立：``eval_registry_results``/``eval_registry_
  runs`` 都不提供订正历史 run 数值列的写入路径（``eval_registry_repo.
  persist_run``/``persist_result`` 幂等更新针对的是"同一次 run 的结果被
  重试上报"，不是"事后编辑一条已完成 run 的分数"——全仓没有任何函数会
  这么做),所以基线也没有"历史事实被悄悄改写"的风险,不需要用快照表
  去冻结一份不可变副本。

  唯一会变化的是"基线随时间增长"（新的 gate 通过 run 不断加进来）——这
  是**期望行为**，不是要防范的漂移：`batch3B-plan.md` 交付物明确要求
  "基线随新 gate-pass run 增长" 这条测试断言，说明基线本来就该是一个
  随历史累积而自然更新的滑动窗口,不是一份需要冻结的快照。

若未来出现"需要能审计『某次回归判定当时用的基线到底是哪些具体
run』"这种要求（比如回归判定本身要接受审计复核，基线事后又因为窗口
继续增长而变了），那时候才需要在 ``detect_regression`` 的结果里落一份
不可变的基线样本快照——本任务的输出（``RegressionVerdict``）已经把
``baseline_n``/``baseline_mean``/``baseline_std`` 摊平记录在返回值里，
调用方如果要落库审计，直接存这个返回值就够，不需要为此单开一张表。

## 显著性判据：mean − k·std 单侧截断（透明、可配、无黑盒）

对每个率（``pass_rate``/``visible_pass_rate``/``held_out_pass_rate``）
独立计算：

    cutoff = baseline_mean − k · baseline_std      （总体标准差 pstdev）
    候选值 < cutoff  → regressed
    候选值 >= cutoff → no_regression

``k`` 默认 ``2.0``——"2 个标准差"是最常见、最容易向非统计背景的人解释
的显著性带宽（近似正态假设下单侧约 97.5% 分位），不引入任何模型/机器
学习式的黑盒判据，且 ``k`` 通过 API 查询参数可调，不同 suite 的容忍度
不同时不需要改代码。

当 ``baseline_std == 0``（历史全部同值，比如一直是 1.0）时公式退化为
``cutoff = baseline_mean``——不需要特判：任何严格低于历史唯一取值的候选
分数在这种"零方差"基线下都是前所未见的下降,理应判回退,公式本身已经
表达了这个意图。

## 样本阈值：最少 5 个基线样本

``DEFAULT_MIN_BASELINE_SAMPLES = 5``。少于 5 个样本时均值/标准差的估计
被单个极端点主导（比如只有 2 个基线样本时,标准差要么是 0（两值相同）
要么是两点间距的一半,任何一种都不是"分布"的合理刻画),据此算出的
cutoff 是有误导性的假精确——本模块选择在这种情况下诚实地报告
``insufficient_baseline``，而不是用一个统计上不可靠的 cutoff 去判
``regressed``/``no_regression``（这正是 batch3B-plan.md/3B6-0 反复点名的
"判据静默做错事"复发模式的一个具体变体：判据本身跑通了、也给出了一个
布尔式的结论，但那个结论建立在样本量撑不住的统计量上）。``5`` 不是
拍脑袋——常见的"最小可用统计量"经验阈值落在 5~30 之间,这里取该区间的
下界:批次任务预估 46 人日、eval run 触发频率目前以 CI/手动为主（非
高频线上流量）,若把门槛定得更高（比如常见的 30）,大量刚起步的 suite
会长期卡在 ``insufficient_baseline``、拿不到任何回归信号,与"报告不足
但仍然有用"的产品目标相悖；``5`` 通过 ``min_baseline_samples`` 参数可调,
更保守的 suite 可以在触发时/查询时调高。

## 三态输出：不用 bool

``STATUS_REGRESSED`` / ``STATUS_NO_REGRESSION`` / ``STATUS_
INSUFFICIENT_BASELINE`` 显式枚举字符串，每个率（metric）各出一个
``MetricVerdict.status``；聚合到 suite 级别的 ``RegressionVerdict.
status`` 规则（``_aggregate``）：

1. 任一率 ``regressed`` → 整体 ``regressed``（回退是最高优先级的坏消息，
   不能被其它率的"看起来正常"掩盖）。
2. 否则,任一率 ``insufficient_baseline``（含"候选值本身是 None，3B6-0
   语义下这个率本来就不适用于这次 run"与"基线样本不足"两种子情形，
   ``MetricVerdict.detail`` 里区分)→ 整体 ``insufficient_baseline``——
   诚实报告"有一个维度我们判不出来"，不能因为另外两个维度"看起来没
   回退"就整体宣称"没回退",那等于把不确定性悄悄吞掉。
3. 三率都有足够样本且都不回退 → ``no_regression``。

## 与引擎层 / ADR-09 的关系

本模块不是门禁（``Score.gate()`` 仍是唯一门禁判定,ADR-09）,是门禁
**之后**的二级信号：一次 run 完全可能 ``gate_passed=True``（过了硬性
门禁）同时又被本模块判 ``regressed``（相对历史基线显著下滑,但还没
差到摸到 ``gate_threshold``）——这正是"回归检测"要补的那个 gate 本身
覆盖不到的盲区,两者不冲突、不是同一件事的两条判定路径。
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.eval_models import EvalRegistryRun, EvalRegistrySuite

# ---------------------------------------------------------------- 常量

STATUS_REGRESSED = "regressed"
STATUS_NO_REGRESSION = "no_regression"
STATUS_INSUFFICIENT_BASELINE = "insufficient_baseline"

VALID_STATUSES = frozenset(
    {STATUS_REGRESSED, STATUS_NO_REGRESSION, STATUS_INSUFFICIENT_BASELINE})

#: 三率——与 ``EvalRegistryRun`` 的列名一一对应，独立做基线/独立判定
#: （3B6-0 语义：任一率的 ``None`` 不得连累另外两个率）。
METRICS: tuple[str, ...] = ("pass_rate", "visible_pass_rate",
                           "held_out_pass_rate")

#: 最少基线样本数，理由见模块 docstring「样本阈值」一节。
DEFAULT_MIN_BASELINE_SAMPLES = 5

#: mean − k·std 里的 k，理由见模块 docstring「显著性判据」一节。
DEFAULT_K = 2.0


class RegressionError(Exception):
    """本模块的用户可见错误基类。"""


class RegressionInputError(RegressionError):
    """``candidate_run_id``/``candidate_scores`` 必须二选一，两者都给或
    都不给都是调用方的错误，不静默挑一个用。"""


class RegressionNotFoundError(RegressionError):
    """``candidate_run_id`` 指向的 run 不存在，或存在但不属于给定的
    ``suite_key``（跨 suite 误传 run_id 是调用方的错误，不该悄悄拿别的
    suite 的基线去比较）。"""


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class MetricVerdict:
    """单个率（pass_rate / visible_pass_rate / held_out_pass_rate）的回退
    判定。``status`` 三态之一，见模块 docstring。"""

    metric: str
    status: str
    candidate_value: float | None
    baseline_n: int
    baseline_mean: float | None
    baseline_std: float | None
    cutoff: float | None
    detail: str

    def to_dict(self) -> dict:
        return {
            "metric": self.metric, "status": self.status,
            "candidate_value": self.candidate_value,
            "baseline_n": self.baseline_n,
            "baseline_mean": self.baseline_mean,
            "baseline_std": self.baseline_std,
            "cutoff": self.cutoff, "detail": self.detail,
        }


@dataclass(frozen=True)
class RegressionVerdict:
    """suite 级别的聚合回退判定。``status`` 三态之一，聚合规则见模块
    docstring「三态输出」一节；``metrics`` 保留每个率各自的判定明细，
    聚合不能吞掉子维度的不确定性。"""

    suite_key: str
    tenant_id: str
    run_id: str | None
    status: str
    metrics: dict[str, MetricVerdict] = field(default_factory=dict)
    min_baseline_samples: int = DEFAULT_MIN_BASELINE_SAMPLES
    k: float = DEFAULT_K

    def to_dict(self) -> dict:
        return {
            "suite_key": self.suite_key, "tenant_id": self.tenant_id,
            "run_id": self.run_id, "status": self.status,
            "metrics": {name: v.to_dict()
                       for name, v in self.metrics.items()},
            "min_baseline_samples": self.min_baseline_samples, "k": self.k,
        }


# ---------------------------------------------------------------- 基线查询

async def _baseline_values(
        session: AsyncSession, *, suite_key: str, tenant_id: str,
        metric: str, before: datetime | None,
        exclude_run_id: str | None) -> list[float]:
    """给定率的基线样本序列：该 ``suite_key``（跨版本聚合，口径同
    ``eval_registry_repo.list_runs``）下 ``gate_passed IS TRUE`` 且该率
    非空的历史 run 取值。

    ``before`` 非空时只取严格早于该时间点的 run——避免用"未来"（相对
    候选 run 而言）的数据去评判一个历史候选,这是时间上的诚实,不是
    随意加的过滤。``exclude_run_id`` 排除候选 run 自身,防止候选值混进
    自己的基线（自己不能是自己的参照系)。
    """
    suite_ids = select(EvalRegistrySuite.id).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key)
    metric_col = getattr(EvalRegistryRun, metric)
    stmt = select(metric_col).where(
        EvalRegistryRun.tenant_id == tenant_id,
        EvalRegistryRun.suite_id.in_(suite_ids),
        EvalRegistryRun.gate_passed.is_(True),
        metric_col.is_not(None))
    if before is not None:
        stmt = stmt.where(EvalRegistryRun.started_at < before)
    if exclude_run_id is not None:
        stmt = stmt.where(EvalRegistryRun.id != exclude_run_id)
    rows = (await session.execute(stmt)).scalars().all()
    return [float(v) for v in rows]


def _evaluate_metric(
        metric: str, candidate_value: float | None,
        baseline_values: list[float], *, min_baseline_samples: int,
        k: float) -> MetricVerdict:
    n = len(baseline_values)

    if candidate_value is None:
        # 3B6-0 语义：候选 run 这个率是 None = 样本不足/不适用（比如
        # held_out_ratio=0 时 held_out_pass_rate 恒为 None）——不当 0/1
        # 参与比较,直接报「判不出来」,不是悄悄跳过当作「没回退」。
        return MetricVerdict(
            metric=metric, status=STATUS_INSUFFICIENT_BASELINE,
            candidate_value=None, baseline_n=n,
            baseline_mean=(statistics.fmean(baseline_values)
                          if baseline_values else None),
            baseline_std=None, cutoff=None,
            detail="candidate run's value for this metric is None "
                  "(insufficient sample / not applicable per 3B6-0 "
                  "semantics) — cannot be compared against a baseline")

    if n < min_baseline_samples:
        mean = statistics.fmean(baseline_values) if baseline_values else None
        return MetricVerdict(
            metric=metric, status=STATUS_INSUFFICIENT_BASELINE,
            candidate_value=candidate_value, baseline_n=n,
            baseline_mean=mean, baseline_std=None, cutoff=None,
            detail=f"baseline has {n} gate-passed sample(s) with a "
                  f"non-null {metric}; need >= {min_baseline_samples} to "
                  "compute a statistically meaningful cutoff")

    mean = statistics.fmean(baseline_values)
    std = statistics.pstdev(baseline_values)
    cutoff = mean - k * std
    if candidate_value < cutoff:
        status = STATUS_REGRESSED
        detail = (f"candidate {candidate_value!r} < cutoff {cutoff!r} "
                  f"(baseline mean={mean!r} std={std!r} over n={n}, k={k!r})")
    else:
        status = STATUS_NO_REGRESSION
        detail = (f"candidate {candidate_value!r} >= cutoff {cutoff!r} "
                  f"(baseline mean={mean!r} std={std!r} over n={n}, k={k!r})")
    return MetricVerdict(
        metric=metric, status=status, candidate_value=candidate_value,
        baseline_n=n, baseline_mean=mean, baseline_std=std, cutoff=cutoff,
        detail=detail)


def _aggregate(metrics: dict[str, MetricVerdict]) -> str:
    statuses = {v.status for v in metrics.values()}
    if STATUS_REGRESSED in statuses:
        return STATUS_REGRESSED
    if STATUS_INSUFFICIENT_BASELINE in statuses:
        return STATUS_INSUFFICIENT_BASELINE
    return STATUS_NO_REGRESSION


# ---------------------------------------------------------------- 主入口

async def detect_regression(
        session: AsyncSession, *, suite_key: str, tenant_id: str = "",
        candidate_run_id: str | None = None,
        candidate_scores: dict[str, float | None] | None = None,
        min_baseline_samples: int = DEFAULT_MIN_BASELINE_SAMPLES,
        k: float = DEFAULT_K) -> RegressionVerdict:
    """给定 suite 与候选（一次已落库的 run，或直接给三率原始值）,对每个
    率独立算基线、独立判定,再聚合成 suite 级别三态结论。

    ``candidate_run_id`` 与 ``candidate_scores`` 二选一（``RegressionInput
    Error``：都给/都不给都拒绝，不猜调用方想要哪个）。给 ``candidate_run_
    id`` 时基线只取该 run ``started_at`` 之前的历史（见 ``_baseline_
    values`` 文档）；给 ``candidate_scores``（形如
    ``{"pass_rate": 0.9, "visible_pass_rate": 0.9,
    "held_out_pass_rate": None}``，缺失的键当 ``None``）时没有时间锚点，
    取当前全部历史基线——这条路径是给"还没落库就想先判一下会不会回退"
    的场景用的（比如触发 run 之前的预检），不要求候选值对应一条真实
    EvalRegistryRun 行。
    """
    if (candidate_run_id is None) == (candidate_scores is None):
        raise RegressionInputError(
            "exactly one of candidate_run_id or candidate_scores must be "
            "given")

    if candidate_run_id is not None:
        run = await session.scalar(select(EvalRegistryRun).where(
            EvalRegistryRun.id == candidate_run_id,
            EvalRegistryRun.tenant_id == tenant_id))
        if run is None:
            raise RegressionNotFoundError(
                f"run not found: {candidate_run_id!r}")
        suite_row = await session.scalar(select(EvalRegistrySuite).where(
            EvalRegistrySuite.id == run.suite_id))
        if suite_row is None or suite_row.suite_key != suite_key:
            raise RegressionNotFoundError(
                f"run {candidate_run_id!r} does not belong to suite "
                f"{suite_key!r}")
        candidate = {"pass_rate": run.pass_rate,
                    "visible_pass_rate": run.visible_pass_rate,
                    "held_out_pass_rate": run.held_out_pass_rate}
        before = run.started_at
        exclude_run_id = run.id
    else:
        candidate = {m: candidate_scores.get(m) for m in METRICS}
        before = None
        exclude_run_id = None

    metrics: dict[str, MetricVerdict] = {}
    for metric in METRICS:
        values = await _baseline_values(
            session, suite_key=suite_key, tenant_id=tenant_id,
            metric=metric, before=before, exclude_run_id=exclude_run_id)
        metrics[metric] = _evaluate_metric(
            metric, candidate[metric], values,
            min_baseline_samples=min_baseline_samples, k=k)

    return RegressionVerdict(
        suite_key=suite_key, tenant_id=tenant_id, run_id=candidate_run_id,
        status=_aggregate(metrics), metrics=metrics,
        min_baseline_samples=min_baseline_samples, k=k)
