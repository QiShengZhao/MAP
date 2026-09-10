"""Eval-prod 背离监控（三期批次 3B2-1，docs/phase3/batch3B-plan.md §4）——
三期最关键任务：3C L-C 以上 optimizer 与 3D prod 实验的硬性准入条件
（plan §21 风险表），也是二期 eval-harness.md §6 承诺「三重防过拟合」里
唯一还没兑现的一环。

**在做什么**：Eval 判定一个 suite「过 / 不过」，靠的是引擎里的断言/打分
函数——这套判定本身有没有跟真实世界脱钩，Eval 自己回答不了这个问题
（不存在"用 A 来验证 A 自己有没有骗人"这种事）。本模块把 suite 近窗口的
eval 分数（``eval_registry_runs``，PLATFORM 库）与同期真实 prod 决策的
结算结果（``DecisionOutcome.verdict``，CATALOG 库，经 H2 冻结事件
``decision.settled`` 产出——见 ``agent.intelligence.outcome.settler`` 模块
docstring「H2 冻结物」一节）放在一起比,给出一个"Eval 说好的时候,prod
是不是真的好"的诚实信号。背离超阈 → 告警 + 冻结该 suite 的 gate 资格
（``app.infra.eval_registry_repo.freeze_gate``,3B0-1 已实现的落点钩子,
本模块只是第一个真正调用它的写入方,与 outcome settler 之于
``decision_outcomes``、guard_metrics_job 之于 ``guard_targets`` 同一
"管子先接好、这个任务第一次真正通水"的关系）。

## 跨库读（P 线内部读合法）

``eval_registry_*`` 六张表随 PLATFORM，``agent_decisions``/
``decision_outcomes`` 随 CATALOG（``app.infra.db_bindings``）——两者判定
所需的数据分别活在两个逻辑库。batch3B-plan.md §4 TASK 3B2-1 明确「P 线
内部读合法」：本模块直接 ``db_mod.session_for(CATALOG)`` 开一个独立会话
读 ``AgentDecision``/``DecisionOutcome``（与 ``outcome.settler`` 自己持有
CATALOG 会话、``scheduling.guard_metrics_job._load_persisted_targets``
自己开 PLATFORM 会话同一先例），不经 ``app/infra/service_client.py`` 的
RPC/快照通路——那条通路是给**服务边界**（``MAPstore/services/*.py``）之间的跨库
访问准备的（``test_db_boundaries.py`` 的 AST 扫描只覆盖
``MAPstore/services/`` 目录），本模块属于 ``agent/intelligence/``（平台内部治理
代码，不是任何一个业务 service），不落在那条边界检查范围内，直连是
明确授权的合法路径。

## 判据：简单透明的差值比较（主判据）+ 相关性（辅助诊断）

主判据是「一致率差值」而不是相关系数——原因是相关系数需要足够多组
「同一天既有 eval 分数又有 prod 结算」的配对样本点（至少 3 组）才谈得上
统计意义，这在 suite 刚起步、prod 决策量还小的阶段几乎总是拿不到（见
``batch3B-plan.md`` §8 风险表「背离监控样本不足（prod 决策量小）」）；
四态判定要求「随时都能给出一个态」，用一个经常性不可用的信号做主判据，
会把大多数真实场景都判成事实上的"判不出来"，这不是四态设计的初衷。
两个聚合率（见下）不需要按天配对，只需要窗口内各自有数据即可算，是
真正随时可用的信号：

    eval_pass_rate  = mean(EvalRegistryRun.pass_rate)，窗口内该 suite 全部
                      run（``EvalRegistryRun.pass_rate`` 本身已经是
                      3B6-0 语义下的「样本不足时 None」，None 值的 run
                      不参与这个均值——不当 0 处理）
    prod_hit_rate   = hit / (hit + miss)，窗口内该 suite.domain 下
                      ``feeds_rsi=True``（即 verdict ∈ {hit, miss}）的
                      结算样本——``confounded``/``inconclusive`` 不计入
                      分子分母，与 ``outcome.settler`` 模块 docstring
                      「宁可丢样本，不可喂噪声」同一取舍：它们本来就不
                      构成关于"这个决策好不好"的证据，混进来只会让
                      prod_hit_rate 本身失真，背离判定就建立在一个已经
                      失真的数字上。

    gap = abs(eval_pass_rate - prod_hit_rate)
    gap > divergence_threshold（默认 0.30） → diverged，否则 aligned

``0.30``——两个 0..1 的比率相差 30 个百分点，在正常的采样噪声下不该
发生（对照 ``regression.py`` 用 mean-2·std 表达"正常波动之外"，这里用
一个更直白的绝对差值：两个概念不同的信号——"Eval 认为多少比例合格"与
"prod 实际多少比例命中"——本来就不是同一个统计量的两次抽样，套用同一套
"历史分布"式的显著性检验反而是**过度精确**;30 个百分点是不需要统计
假设、任何非统计背景的人都能立刻判断"这明显不对"的量级,可经查询参数/
调用方覆盖,不是写死的唯一真理)。

相关系数（``correlation``）作为**辅助诊断字段**一并算出：按 UTC 自然日
分桶，同一天内既有 eval run（pass_rate 非空）又有 prod 结算样本
（feeds_rsi=True）的日子配成一对 ``(日均 eval pass_rate, 日均 prod hit
rate)``，配对天数 ≥ 3 时算 Pearson 相关系数，否则 ``correlation=None``
（``correlation_n_buckets`` 如实报出实际配对到的天数,不是悄悄给
0.0)——这个数字不参与 diverged/aligned 判定，只是周报里额外的一条
诊断信息（"两条曲线走势像不像"），因为它的可用性天然比 gap 差值脆弱得
多，不适合做四态判定要求的"随时可给结论"的主判据。

## 四态语义

- ``diverged``：两侧都有足够样本，``gap > divergence_threshold``。
- ``aligned``：两侧都有足够样本，``gap <= divergence_threshold``。
- ``insufficient_samples``：**样本不足**（不是"无背离"）——细分两种
  情形，都在 ``detail`` 里说明具体是哪一种：
    1. prod 侧已结算样本（feeds_rsi=True）少于 ``min_settled_samples``
       （默认 20，batch3B-plan.md §4 明定的硬性下限）；
    2. suite 侧窗口内没有任何可用 eval run（``eval_run_count == 0`` 或
       全部 run 的 pass_rate 都是 None）。
  即使 prod 侧样本充足，只要 eval 侧没有可比数据，同样报样本不足，不能
  因为"另一侧凑够了"就编一个结论出来。
- ``not_applicable``：suite 与 prod 之间**结构性**没有对应关系——
  ``suite.domain`` 为空,或该 domain 在 prod 环境里从未产生过任何
  ``AgentDecision``（不限时间窗口的存在性检查,与"窗口内样本不足"是两回
  事：后者是"这条通道有水但还没流够",前者是"这条通道压根不存在"）。

``insufficient_samples`` 与 ``not_applicable`` 的区分依据同一条原则贯穿
本仓库多处（3B6-0 空 held-out 集、``regression.py`` 的
``insufficient_baseline``）：**判不出来的原因本身也要如实报出来**,不能
为了凑出一个二元结论把"数据还没来"和"这里压根不该有数据"混成一类。

## 冻结 / 告警

``diverged`` 时：
1. 调 ``eval_registry_repo.freeze_gate``（3B0-1 已实现,冻结不需要审批
   凭据——与 RSI guard 的 tighten 不对称规则同精神,收紧不需要人审)——
   每次判定为 diverged 都会重新执行一次（幂等,收紧本身没有"重复执行"
   的风险,不像放松那样需要审批凭据)。
2. 发一条告警——**新开专用频道** ``EVAL_DIVERGENCE_ALERT_CHANNEL``
   （``eval:divergence:alerts``）而不是并入 F-23 的
   ``engine:guard_metrics:alerts``：两者语义不同（劣化回滚 vs. eval
   判据本身失信),``guard_metrics_hook.py`` 模块 docstring 自己点明了
   "复用"复用的是**机制**（``log.warning`` + ``redis_client.publish`` 到
   一个专用频道，不新建通知系统)而不是要求所有告警共用同一个频道
   （burn_monitor 的 "budget:alerts" 与 guard_metrics 的
   "engine:guard_metrics:alerts" 本身就是两个不同频道复用同一机制的
   先例)——本模块沿用这个机制,开自己的频道,不把"eval 判据失信"这条
   完全不同类别的信号混进"部署劣化回滚"频道的消费方逻辑里。
   告警只在**这份周报第一次生成**时触发一次（``persist_divergence_
   report`` 的 ``created`` 返回值)——同一 ISO 周内的重试/补跑不会重复
   告警刷屏,这条去重发生在应用层（"这份报告是不是第一次写入"),不需要
   额外的 redis 去重键。
"""
from __future__ import annotations

import json
import logging
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.eval_models import EvalRegistryRun, EvalRegistrySuite
from agent.domain.models import AgentDecision, DecisionOutcome
from map_platform import db as db_mod
from app.infra import eval_registry_repo as repo
from map_platform.db_bindings import CATALOG
from map_platform.redis_client import redis_client

log = logging.getLogger("eval-divergence")

# ---------------------------------------------------------------- 常量

STATUS_DIVERGED = "diverged"
STATUS_ALIGNED = "aligned"
STATUS_INSUFFICIENT_SAMPLES = "insufficient_samples"
STATUS_NOT_APPLICABLE = "not_applicable"

VALID_STATUSES = frozenset(
    {STATUS_DIVERGED, STATUS_ALIGNED, STATUS_INSUFFICIENT_SAMPLES,
     STATUS_NOT_APPLICABLE})

#: 近窗口天数——batch3B-plan.md §4 没有钉死具体天数，只要求「近窗口」；
#: 14 天是"能积累到有意义的样本量"与"不会把太久以前、可能已经过时的
#: eval 判据版本也拉进同一次比较"之间的折中，可经参数覆盖。
DEFAULT_WINDOW_DAYS = 14

#: batch3B-plan.md §4 明定的硬性下限：少于这个数量的已结算样本，报
#: insufficient_samples，不报 aligned（防「判据静默做错事」）。
DEFAULT_MIN_SETTLED_SAMPLES = 20

#: gap 判据阈值，理由见模块 docstring「判据」一节。
DEFAULT_DIVERGENCE_THRESHOLD = 0.30

#: 相关系数辅助诊断所需的最少配对天数——少于这个数量的日度配对，相关
#: 系数在统计上没有意义（2 个点必然"完美相关"，是假精确），报 None 而
#: 不是编一个数字出来（同 regression.py 的 DEFAULT_MIN_BASELINE_SAMPLES
#: 取舍精神，只是这里的"样本"单位是"配对天"不是"配对 run"）。
MIN_CORRELATION_BUCKETS = 3

#: 3B2-1 新开的告警频道，理由见模块 docstring「冻结 / 告警」一节。
EVAL_DIVERGENCE_ALERT_CHANNEL = "eval:divergence:alerts"


class DivergenceError(Exception):
    """本模块的用户可见错误基类。"""


class DivergenceNotFoundError(DivergenceError):
    """``suite_key`` 在 Registry 里不存在。"""


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class DivergenceVerdict:
    """一次背离判定的完整结果。``status`` 四态之一，见模块 docstring。"""

    suite_key: str
    suite_id: str
    tenant_id: str
    domain: str
    status: str
    window_days: int
    window_start: datetime
    window_end: datetime
    eval_run_count: int
    eval_pass_rate: float | None
    prod_settled_count: int
    prod_hit_count: int
    prod_miss_count: int
    prod_hit_rate: float | None
    gap: float | None
    divergence_threshold: float
    min_settled_samples: int
    correlation: float | None
    correlation_n_buckets: int
    detail: str

    def to_dict(self) -> dict:
        return {
            "suite_key": self.suite_key, "suite_id": self.suite_id,
            "tenant_id": self.tenant_id, "domain": self.domain,
            "status": self.status, "window_days": self.window_days,
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "eval_run_count": self.eval_run_count,
            "eval_pass_rate": self.eval_pass_rate,
            "prod_settled_count": self.prod_settled_count,
            "prod_hit_count": self.prod_hit_count,
            "prod_miss_count": self.prod_miss_count,
            "prod_hit_rate": self.prod_hit_rate, "gap": self.gap,
            "divergence_threshold": self.divergence_threshold,
            "min_settled_samples": self.min_settled_samples,
            "correlation": self.correlation,
            "correlation_n_buckets": self.correlation_n_buckets,
            "detail": self.detail,
        }


# ---------------------------------------------------------------- 相关系数（辅助诊断）

def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    denom = (var_x * var_y) ** 0.5
    if denom == 0:
        # 任一序列零方差（全程同值）——相关系数在数学上未定义，不是 0。
        return None
    return cov / denom


def _daily_correlation(
        eval_runs: list[EvalRegistryRun],
        prod_rows: list[tuple[datetime, str]]) -> tuple[float | None, int]:
    """按 UTC 自然日分桶配对，返回 ``(correlation, 配对天数)``。理由见
    模块 docstring「判据」一节。"""
    eval_buckets: dict[date, list[float]] = {}
    for r in eval_runs:
        if r.pass_rate is None or r.started_at is None:
            continue
        eval_buckets.setdefault(r.started_at.date(), []).append(r.pass_rate)

    prod_buckets: dict[date, list[float]] = {}
    for settled_at, verdict in prod_rows:
        if settled_at is None or verdict not in ("hit", "miss"):
            continue
        prod_buckets.setdefault(settled_at.date(), []).append(
            1.0 if verdict == "hit" else 0.0)

    common_days = sorted(set(eval_buckets) & set(prod_buckets))
    n_buckets = len(common_days)
    if n_buckets < MIN_CORRELATION_BUCKETS:
        return None, n_buckets

    xs = [statistics.fmean(eval_buckets[d]) for d in common_days]
    ys = [statistics.fmean(prod_buckets[d]) for d in common_days]
    return _pearson(xs, ys), n_buckets


# ---------------------------------------------------------------- 主入口：纯判定（不落库）

async def detect_divergence(
        platform_session: AsyncSession, *, suite_key: str,
        tenant_id: str = "", window_days: int = DEFAULT_WINDOW_DAYS,
        min_settled_samples: int = DEFAULT_MIN_SETTLED_SAMPLES,
        divergence_threshold: float = DEFAULT_DIVERGENCE_THRESHOLD,
        now: datetime | None = None) -> DivergenceVerdict:
    """给定 suite，算一次四态背离判定。纯读、不落库、不告警、不冻结
    ——与 ``regression.detect_regression`` 同一分工（判定与副作用分离，
    副作用在 ``generate_and_persist_report``）。

    ``platform_session`` 是调用方已持有的 PLATFORM 会话（查
    ``eval_registry_suites``/``eval_registry_runs``）；本函数内部另开一个
    独立的 CATALOG 会话读 ``agent_decisions``/``decision_outcomes``（见
    模块 docstring「跨库读」）,用完即关,不长期持有。
    """
    now = now or datetime.utcnow()
    window_start = now - timedelta(days=window_days)

    suite_row = await platform_session.scalar(
        select(EvalRegistrySuite)
        .where(EvalRegistrySuite.tenant_id == tenant_id,
              EvalRegistrySuite.suite_key == suite_key)
        .order_by(EvalRegistrySuite.version.desc()).limit(1))
    if suite_row is None:
        raise DivergenceNotFoundError(f"suite not found: {suite_key!r}")
    domain = suite_row.domain

    def _verdict(status: str, detail: str, **overrides) -> DivergenceVerdict:
        base = dict(
            suite_key=suite_key, suite_id=suite_row.id, tenant_id=tenant_id,
            domain=domain, status=status, window_days=window_days,
            window_start=window_start, window_end=now, eval_run_count=0,
            eval_pass_rate=None, prod_settled_count=0, prod_hit_count=0,
            prod_miss_count=0, prod_hit_rate=None, gap=None,
            divergence_threshold=divergence_threshold,
            min_settled_samples=min_settled_samples, correlation=None,
            correlation_n_buckets=0, detail=detail)
        base.update(overrides)
        return DivergenceVerdict(**base)

    if not domain:
        return _verdict(
            STATUS_NOT_APPLICABLE,
            "suite has no domain assigned (EvalRegistrySuite.domain is "
            "empty) — there is no prod decision channel it could possibly "
            "correspond to")

    # --- eval 侧：窗口内该 suite_key（跨版本聚合）的 run ---
    suite_ids = select(EvalRegistrySuite.id).where(
        EvalRegistrySuite.tenant_id == tenant_id,
        EvalRegistrySuite.suite_key == suite_key)
    eval_runs = list((await platform_session.scalars(
        select(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == tenant_id,
            EvalRegistryRun.suite_id.in_(suite_ids),
            EvalRegistryRun.started_at >= window_start,
            EvalRegistryRun.started_at <= now))).all())
    eval_run_count = len(eval_runs)
    eval_pass_values = [r.pass_rate for r in eval_runs if r.pass_rate is not None]
    eval_pass_rate = (statistics.fmean(eval_pass_values)
                      if eval_pass_values else None)

    # --- prod 侧：结构性存在性 + 窗口内已结算样本（跨库读，见模块 docstring）---
    async with db_mod.session_for(CATALOG) as cdb:
        has_any_decision = await cdb.scalar(
            select(AgentDecision.id).where(
                AgentDecision.tenant_id == tenant_id,
                AgentDecision.domain == domain,
                AgentDecision.env == "prod").limit(1))
        if has_any_decision is None:
            return _verdict(
                STATUS_NOT_APPLICABLE,
                f"domain {domain!r} has never produced any prod "
                "AgentDecision for this tenant — structurally no prod "
                "counterpart exists (not merely 'not enough yet')")

        settled_rows = list((await cdb.execute(
            select(DecisionOutcome.settled_at, DecisionOutcome.verdict)
            .join(AgentDecision, AgentDecision.id == DecisionOutcome.decision_id)
            .where(AgentDecision.tenant_id == tenant_id,
                  AgentDecision.domain == domain,
                  AgentDecision.env == "prod",
                  DecisionOutcome.feeds_rsi.is_(True),
                  DecisionOutcome.settled_at.isnot(None),
                  DecisionOutcome.settled_at >= window_start,
                  DecisionOutcome.settled_at <= now))).all())

    prod_settled_count = len(settled_rows)
    prod_hit_count = sum(1 for _, v in settled_rows if v == "hit")
    prod_miss_count = sum(1 for _, v in settled_rows if v == "miss")
    prod_hit_rate = (prod_hit_count / prod_settled_count
                     if prod_settled_count else None)

    if prod_settled_count < min_settled_samples:
        return _verdict(
            STATUS_INSUFFICIENT_SAMPLES,
            f"only {prod_settled_count} settled prod sample(s) "
            f"(feeds_rsi=True) for domain {domain!r} in the last "
            f"{window_days}d window; need >= {min_settled_samples} before "
            "a divergence conclusion can be drawn",
            eval_run_count=eval_run_count, eval_pass_rate=eval_pass_rate,
            prod_settled_count=prod_settled_count,
            prod_hit_count=prod_hit_count, prod_miss_count=prod_miss_count,
            prod_hit_rate=prod_hit_rate)

    if eval_run_count == 0 or eval_pass_rate is None:
        return _verdict(
            STATUS_INSUFFICIENT_SAMPLES,
            f"suite {suite_key!r} has no eval run in the last "
            f"{window_days}d window with a computable pass_rate "
            f"({eval_run_count} run(s) found) — cannot compare against "
            "the prod signal even though prod has enough settled samples",
            eval_run_count=eval_run_count, eval_pass_rate=eval_pass_rate,
            prod_settled_count=prod_settled_count,
            prod_hit_count=prod_hit_count, prod_miss_count=prod_miss_count,
            prod_hit_rate=prod_hit_rate)

    gap = abs(eval_pass_rate - prod_hit_rate)
    correlation, n_buckets = _daily_correlation(eval_runs, settled_rows)
    status = STATUS_DIVERGED if gap > divergence_threshold else STATUS_ALIGNED
    detail = (
        f"eval_pass_rate={eval_pass_rate!r} vs prod_hit_rate="
        f"{prod_hit_rate!r} (n={prod_settled_count}), gap={gap!r} "
        f"{'>' if status == STATUS_DIVERGED else '<='} threshold "
        f"{divergence_threshold!r}")
    return _verdict(
        status, detail, eval_run_count=eval_run_count,
        eval_pass_rate=eval_pass_rate, prod_settled_count=prod_settled_count,
        prod_hit_count=prod_hit_count, prod_miss_count=prod_miss_count,
        prod_hit_rate=prod_hit_rate, gap=gap, correlation=correlation,
        correlation_n_buckets=n_buckets)


# ---------------------------------------------------------------- 编排：判定 + 落库 + 冻结 + 告警

def _iso_week_report_key(suite_id: str, when: datetime) -> str:
    """幂等报告键——见 ``EvalRegistryDivergenceReport`` 模块 docstring。"""
    iso_year, iso_week, _ = when.isocalendar()
    return f"{suite_id}:{iso_year}-W{iso_week:02d}"


async def _alert_diverged(verdict: DivergenceVerdict) -> None:
    payload = {
        "suite_key": verdict.suite_key, "tenant_id": verdict.tenant_id,
        "domain": verdict.domain, "kind": "eval_prod_divergence",
        "eval_pass_rate": verdict.eval_pass_rate,
        "prod_hit_rate": verdict.prod_hit_rate, "gap": verdict.gap,
        "divergence_threshold": verdict.divergence_threshold,
        "prod_settled_count": verdict.prod_settled_count,
        "detail": verdict.detail,
    }
    log.warning(
        "EVAL-PROD DIVERGENCE suite=%s tenant=%s domain=%s "
        "eval_pass_rate=%s prod_hit_rate=%s gap=%s",
        verdict.suite_key, verdict.tenant_id, verdict.domain,
        verdict.eval_pass_rate, verdict.prod_hit_rate, verdict.gap)
    await redis_client.publish(
        EVAL_DIVERGENCE_ALERT_CHANNEL, json.dumps(payload, ensure_ascii=False))


async def generate_and_persist_report(
        platform_session: AsyncSession, *, suite_key: str,
        tenant_id: str = "", window_days: int = DEFAULT_WINDOW_DAYS,
        min_settled_samples: int = DEFAULT_MIN_SETTLED_SAMPLES,
        divergence_threshold: float = DEFAULT_DIVERGENCE_THRESHOLD,
        now: datetime | None = None) -> dict:
    """完整一轮：判定（``detect_divergence``）→ 落库周报行（幂等，按
    ISO 周分桶）→ ``diverged`` 时冻结 gate + （首次生成本周报告时）告警。

    整个函数是一次提交（``platform_session.commit()`` 在末尾）——判定读
    的是 PLATFORM + CATALOG 两个会话，但落库（周报行 + gate 冻结）只写
    PLATFORM，一次提交足够，不需要跨库事务（与
    ``outcome.settler._backfill_trajectory`` 的"结算行是权威、轨迹回填
    是尽力而为的衍生投影"不同类：这里没有第二个库需要写，判定阶段的
    CATALOG 会话是只读且已经在 ``detect_divergence`` 内部关闭）。

    返回值是可以直接序列化给 HTTP 响应/日志的 dict，带 ``report_key``/
    ``created``/``alerted``/``gate_frozen`` 四个执行记录字段，供 API/
    job 层观察这次编排实际做了什么。
    """
    now = now or datetime.utcnow()
    verdict = await detect_divergence(
        platform_session, suite_key=suite_key, tenant_id=tenant_id,
        window_days=window_days, min_settled_samples=min_settled_samples,
        divergence_threshold=divergence_threshold, now=now)

    report_key = _iso_week_report_key(verdict.suite_id, now)
    gate_frozen = False
    if verdict.status == STATUS_DIVERGED:
        threshold_row = await _get_or_create_threshold(
            platform_session, suite_key=suite_key, tenant_id=tenant_id)
        await repo.freeze_gate(
            platform_session, threshold_row,
            reason=f"eval-prod divergence monitor (3B2-1): {verdict.detail}")
        gate_frozen = True

    row, created = await repo.persist_divergence_report(
        platform_session, suite_key=suite_key, report_key=report_key,
        tenant_id=tenant_id, domain=verdict.domain, status=verdict.status,
        window_days=verdict.window_days, window_start=verdict.window_start,
        window_end=verdict.window_end, eval_run_count=verdict.eval_run_count,
        eval_pass_rate=verdict.eval_pass_rate,
        prod_settled_count=verdict.prod_settled_count,
        prod_hit_count=verdict.prod_hit_count,
        prod_miss_count=verdict.prod_miss_count,
        prod_hit_rate=verdict.prod_hit_rate, gap=verdict.gap,
        divergence_threshold=verdict.divergence_threshold,
        min_settled_samples=verdict.min_settled_samples,
        correlation=verdict.correlation,
        correlation_n_buckets=verdict.correlation_n_buckets,
        alerted=False, gate_frozen=gate_frozen, detail=verdict.detail)

    alerted = False
    if verdict.status == STATUS_DIVERGED and created:
        # 只在这份周报第一次落库时告警——见模块 docstring「冻结 / 告警」。
        await _alert_diverged(verdict)
        alerted = True
        row.alerted = True
        await platform_session.flush()

    await platform_session.commit()
    result = verdict.to_dict()
    result.update(report_key=report_key, report_id=row.id, created=created,
                  alerted=alerted, gate_frozen=gate_frozen)
    return result


async def _get_or_create_threshold(session: AsyncSession, *, suite_key: str,
                                   tenant_id: str):
    """本模块独立的小工具函数,不 import ``agent.intelligence.eval_registry.
    service``——避免仅为复用四行 select-or-insert 逻辑而在两个本可以
    互不依赖的编排模块之间建立 import 关系（``regression.py`` 同样不
    依赖 ``service.py``，是这个包内已经确立的先例）。"""
    from app.domain.eval_models import EvalRegistryThreshold
    row = await session.scalar(select(EvalRegistryThreshold).where(
        EvalRegistryThreshold.tenant_id == tenant_id,
        EvalRegistryThreshold.suite_key == suite_key))
    if row is None:
        row = EvalRegistryThreshold(tenant_id=tenant_id, suite_key=suite_key)
        session.add(row)
        await session.flush()
    return row


# ---------------------------------------------------------------- 查询：最近一次判定

async def latest_report(session: AsyncSession, *, suite_key: str,
                        tenant_id: str = ""):
    """最近一次已落库的周报行——``GET /v1/eval/suites/{suite_key}/
    divergence`` 的数据源，只读，不触发新的判定/告警/冻结。"""
    from app.domain.eval_models import EvalRegistryDivergenceReport
    return await session.scalar(
        select(EvalRegistryDivergenceReport)
        .where(EvalRegistryDivergenceReport.tenant_id == tenant_id,
              EvalRegistryDivergenceReport.suite_key == suite_key)
        .order_by(EvalRegistryDivergenceReport.generated_at.desc())
        .limit(1))


def report_public(row) -> dict:
    if row is None:
        return {"status": "no_report_yet"}
    return {
        "id": row.id, "suite_key": row.suite_key, "domain": row.domain,
        "report_key": row.report_key, "status": row.status,
        "window_days": row.window_days,
        "window_start": row.window_start.isoformat()
                        if row.window_start else None,
        "window_end": row.window_end.isoformat() if row.window_end else None,
        "eval_run_count": row.eval_run_count,
        "eval_pass_rate": row.eval_pass_rate,
        "prod_settled_count": row.prod_settled_count,
        "prod_hit_count": row.prod_hit_count,
        "prod_miss_count": row.prod_miss_count,
        "prod_hit_rate": row.prod_hit_rate, "gap": row.gap,
        "divergence_threshold": row.divergence_threshold,
        "min_settled_samples": row.min_settled_samples,
        "correlation": row.correlation,
        "correlation_n_buckets": row.correlation_n_buckets,
        "alerted": row.alerted, "gate_frozen": row.gate_frozen,
        "detail": row.detail,
        "generated_at": row.generated_at.isoformat()
                        if row.generated_at else None,
    }
