"""Outcome 结算器窄通路（3A0-5）——学习链第一断点。

``decision_outcomes`` 建表至今零写入方（batch3A-plan.md §0）：``settle_at``
无人扫、``feeds_rsi`` 恒 False，``engine/rsi/outcomes.py::summarize()`` 常年
吃空集。本模块是那个唯一写入方，链路：

    scheduler tick（或手动调用 ``run_once``）
      -> 扫 ``agent_decisions`` 里「已生效（acted_at 非空）、未被驳回/取消、
         结算时刻已到、且还没有 primary 窗口结算行」的候选（单批 ≤500）
      -> per-domain ``OutcomeResolver.observe()`` 取当前观测值
      -> 判 verdict（hit/miss/inconclusive/confounded，规则见下方
         「verdict 判定规则」与 ``OutcomeSettler._resolve_verdict``）
      -> 写一行 ``DecisionOutcome``（PLATFORM 权威会话）
      -> 尽力回填同 ``decision_id`` 的 ``AgentTrajectory.outcome_verdict``
         并搭车写一条 ``Outcome -> Decision`` 血缘边（3A6-1 首批写入方①，
         H8，见 ``_backfill_trajectory``）（PLATFORM 会话，独立事务——两库
         不通，失败只记日志见 ``MAPstore/services/shop_erp/api.py::
         _capture_rejection_eval_case`` 同款「两阶段尽力而为」先例）
      -> 同一 PLATFORM 事务写 ``decision_outcome_event_outbox`` 投递意图
      -> 重试 worker 经幂等内部 RPC 交给 ERP-owned outbox 发事件

== H2 冻结物：``decision.settled`` 事件体 ==============================

事件体字段共 12 个，其中 **8 个是 H2 正式冻结、下游可依赖的契约字段**
（parallel-plan.md §5 H2：P → E / D / 3B）：

    decision_id      str    对应 agent_decisions.id
    window           str    本任务只产出 "primary"；多窗口是预留值域
    verdict          str    hit | miss | inconclusive | confounded
    observed_delta   float | None   观测值 - 基线；confounded/取数未遂时为 None
    baseline_value   float | None   反事实基线（本任务固定 baseline_source=
                                    "history"，取自决策快照里的信号值）
    feeds_rsi        bool   仅 verdict ∈ {hit, miss} 为 True
    env              str    sim | prod，与 decision 一致
    tenant_id        str

其余 5 个字段（domain / playbook_id / observed_signal / confounded_reason /
settled_at）是本任务顺手带上的调试/下游便利信息，**不在 H2 冻结承诺范围
内**，未来可能调整或移除，下游不应把它们当契约依赖，只应依赖上面那 8 个。

违约处理走 parallel-plan.md §5 底部的「变更单」流程，不静默改字段。

== verdict 判定规则 ====================================================

1. **baseline 缺失** → ``confounded`` / ``confounded_reason="baseline_missing"``。
   baseline 固定取自 ``decision.snapshot_json["signals"][expected_signal]``
   （决策时点快照，``baseline_source="history"``——3D 前的历史基线口径按
   batch3A-plan.md §2.3 TASK 3A0-5 明定）。快照没捕获这个信号（比如批次 F
   引擎前的 legacy 决策，``snapshot_json.signals`` 恒为空）就没有反事实可比，
   这是结构性缺失，不重试。
2. **外生冲击命中** → ``confounded`` / ``confounded_reason=<shock 原因>``。
   查 ``registered_exogenous_shocks()``（进程内注册表，见下方「已知局限」）。
3. **取数失败**（``OutcomeResolver.observe`` 抛 ``ResolverError``）→ 重试；
   同一 ``decision_id`` 连续失败达到 ``max_resolve_attempts``（默认 3，跨
   tick 累计，进程内内存计数）才转终态 ``inconclusive``，之前的失败**不
   落任何行**——让下一轮 tick 自然重新扫到它。
4. **噪声地板未过**（``SignalSpec.is_detectable`` 判否，仅对声明了
   ``NoiseModel`` 的 external 信号生效）→ ``inconclusive``。
5. 否则按 ``expected_direction`` + ``expected_min_delta`` 判 hit/miss：
   方向对且 ``abs(delta) >= expected_min_delta`` → ``hit``；否则 ``miss``。
   （防御性兜底：``expected_direction`` 未声明时也判 ``inconclusive``，不
   在四态判定规则之列，纯粹是不让脏数据把结算器打炸。）

``feeds_rsi`` 仅在 verdict ∈ {hit, miss} 时置 True——这是 RSI 训练信号的
准入闸门（``DecisionOutcome.feeds_rsi`` 字段本身的既有语义，本模块只是
第一个真正执行它的写入方）。

== 幂等与批量语义 ======================================================

- 候选查询本身就是幂等的准入闸：``NOT EXISTS`` 一行
  ``decision_outcomes(decision_id, window="primary")`` 的子查询——已结算的
  决策不会被再次选中，不需要额外的「已处理」标记。
- ``Unique(decision_id, window)``（迁移 0116）是并发/重试下的最后一道防线：
  两个进程同时选中同一决策时，后提交的一方 flush 时撞唯一键，本模块捕获
  ``IntegrityError`` 后回滚该决策的这一小段事务、记日志、跳过，不影响本批
  其余决策的处理。
- 每个决策独立开关（写 DecisionOutcome + PLATFORM relay outbox）与提交：一个决策
  的失败不牵连同批其它决策（不共享未提交的事务状态）。
- 单批 ≤500（``DEFAULT_BATCH_LIMIT``）：候选查询本身按 ``acted_at`` 升序，
  最老的最先处理；若候选数达到批大小上限，视为落后信号（``capped=True``），
  由调用方（tick 循环）记警告日志。

== 观测值取数的真实来源与局限 ==========================================

默认走 ``RegisteredOutcomeResolver``：按 decision 的 tenant/env/application
读取已注册、策略授权的 owner HTTP DTO，在 Thor 自有表中事务持久化游标和
滚动观测。当前仅支持三个应用级聚合信号（退款额/取消数/改价次数），窗口
固定 7d/1d。不导入 Commerce 或 legacy 进程内 feed；来源、凭据、provenance、
HTTP 或回放不可用时保持 pending，不把缺失数据变为零或耗尽重试后伪造结论。
细节和 parent 模型/迁移/部署集成要求见 ``thor/connectors/README.md``。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError

from thor.core.config import settings
from thor.domain import guard_models
from thor.domain.lineage_models import EdgeType
from thor.domain.metric_models import MetricSpec
from thor.data.analytics.metrics.registry import canonical_metric_name
from thor.domain.models import (
    AgentDecision, AgentTrajectory, DecisionOutcome,
    DecisionOutcomeEventOutbox,
)
from thor.core import db as db_mod
from thor.core.db_bindings import PLATFORM
from thor.connectors.bridge import RegisteredOutcomeEventClient
from thor.intelligence.lineage import record_edge
from thor.intelligence.outcome.resolvers import (OutcomeResolver, ResolverError,
                                                ResolverPendingError, default_resolvers)
from thor.scheduling import registry

log = logging.getLogger("outcome-settler")

WINDOW_PRIMARY = "primary"
DEFAULT_BATCH_LIMIT = 500
DEFAULT_MAX_RESOLVE_ATTEMPTS = 3
# 候选超集拉取上限：查询按 acted_at 升序拉这么多「结构上有资格」的决策，
# 再在内存里按真正的 settle_at（acted_at + lag + window）过滤「已到期」。
# 比 batch limit 更宽，是为了不让「前面一堆还没到期的」把真正到期的挤出
# 单次拉取窗口之外。
_CANDIDATE_SCAN_LIMIT = 4000


class _StillRetrying(Exception):
    """内部信号：取数失败但未到重试上限，本轮不落任何行，静默跳过。"""


# ---------------------------------------------------------------- 外生冲击

@dataclass(frozen=True)
class ExogenousShock:
    """confounded 规则库最小集之一：已知的外生冲击窗口（如支付通道故障、
    第三方平台核心算法更新）。``domain`` 与 ``AgentDecision.domain`` 对应。

    **进程内注册表本身仍是零生产调用方**（3A0-8b 只补了持久化读路径，
    没有新增任何 domain 侧在真实外生事件发生时调用 ``register_exogenous_
    shock`` 或写 ``exogenous_shocks`` 表的生产代码——运维 SQL 直写该表是
    3A0-8b 明确的交付范围，"谁在事件发生时自动登记"仍是空白，见任务
    报告）。``_active_shock`` 现在会额外查
    ``app.domain.guard_models.ExogenousShockRecord`` 持久化表（3A0-8b），
    运维可以绕开代码直接写库登记一次冲击，settler 下一轮就能读到——这条
    路径本身是真实、可用的，只是"自动发现外生事件并登记"这半仍未实现。
    """

    domain: str
    reason: str
    starts_at: datetime
    ends_at: datetime


_shocks: list[ExogenousShock] = []


def register_exogenous_shock(shock: ExogenousShock) -> None:
    _shocks.append(shock)


def registered_exogenous_shocks() -> tuple[ExogenousShock, ...]:
    return tuple(_shocks)


def _reset_exogenous_shocks_for_tests() -> None:
    _shocks.clear()


async def _active_shock(cdb, *, tenant_id: str, env: str, domain: str,
                        window_start: datetime, window_end: datetime) -> str:
    """外生冲击命中检查——两个来源合并（3A0-8b：持久化落地，见
    ``app.domain.guard_models.ExogenousShockRecord``）：

    1. 进程内注册表（``_shocks``，本模块既有的测试注入通道，保持原样，
       不带 tenant_id/env 过滤——``test_verdict_confounded_exogenous_
       shock`` 等既有测试直接依赖这个精确行为，不作改动）。
    2. 持久化表（运维 SQL 登记，无 API，见 ``batch3A-plan.md`` §2.3
       TASK 3A0-8b「顺手做」条目）——settler 已经持有 ``cdb``（CATALOG
       会话），复用同一会话查询，不额外开连接。命名与既有内存注册表的
       ``domain`` 字段对齐（详见 ``guard_models.ExogenousShockRecord``
       docstring 里对任务原文「signal」列名的偏差说明）。
    """
    for s in _shocks:
        if s.domain == domain and s.starts_at <= window_end \
                and s.ends_at >= window_start:
            return s.reason
    return await guard_models.active_exogenous_shock_reason(
        cdb, tenant_id=tenant_id, env=env, domain=domain,
        window_start=window_start, window_end=window_end)


# ---------------------------------------------------------------- 判定辅助

def _settle_at(decision: AgentDecision) -> datetime:
    """结算时刻 = acted_at + activation_lag_sec + observation_window_sec
    （与 ``engine.contracts.Playbook.settle_offset_seconds`` 同一口径，
    只是这里从已落库的决策行取值，不依赖内存中的 Playbook 对象）。"""
    offset = (decision.activation_lag_sec or 0) \
        + (decision.observation_window_sec or 0)
    return decision.acted_at + timedelta(seconds=offset)


def _baseline_value(decision: AgentDecision) -> float | None:
    """baseline_source 固定为 "history"：取自决策时点快照里的信号值
    （3D 实验平台落地前的口径，见 batch3A-plan.md §2.3）。"""
    signals = (decision.snapshot_json or {}).get("signals") or {}
    raw = signals.get(decision.expected_signal)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _direction_ok(direction: str, delta: float) -> bool:
    if direction == "up":
        return delta >= 0
    if direction == "down":
        return delta <= 0
    return False


def _judge_hit_miss(decision: AgentDecision, delta: float) -> str:
    if decision.expected_direction not in ("up", "down"):
        # 不在四态判定规则的规格清单里——纯防御：没声明方向的决策没有
        # 可判定的预期，判 inconclusive 而不是编一个方向出来。
        return "inconclusive"
    if _direction_ok(decision.expected_direction, delta) \
            and abs(delta) >= decision.expected_min_delta:
        return "hit"
    return "miss"


async def _registry_metric_identity(cdb, decision: AgentDecision) -> tuple[str, int]:
    """Snapshot an exact active Metric Registry identity at settlement time.

    ``expected_signal`` is an existing decision field, not a new metric. An
    unregistered or inactive signal is deliberately left unlinked so outcome
    settlement cannot invent a metric definition.
    """
    name = canonical_metric_name(str(decision.expected_signal or ""))
    if not name:
        return "", 0
    metric = await cdb.scalar(select(MetricSpec).where(
        MetricSpec.name == name, MetricSpec.status == "active"))
    if metric is None or int(metric.current_version or 0) < 1:
        return "", 0
    return name, int(metric.current_version)


@dataclass(frozen=True)
class _Verdict:
    verdict: str
    observed_delta: float | None
    baseline_value: float | None
    baseline_source: str
    observed_signal: str
    confounded_reason: str
    notes: str

    @property
    def feeds_rsi(self) -> bool:
        return self.verdict in ("hit", "miss")


# ---------------------------------------------------------------- 结算主体

@dataclass
class SettleOutcome:
    decision_id: str
    verdict: str
    feeds_rsi: bool


@dataclass
class SettleBatchResult:
    candidates: int
    settled: list[SettleOutcome] = field(default_factory=list)
    still_retrying: int = 0
    capped: bool = False


class OutcomeSettler:
    """结算器实例。持有域 Resolver 注册表 + 跨 tick 的重试计数（进程内
    内存态——重启即清零，与本任务其它「窄通路」内存态组件同一取舍，见
    模块 docstring「已知局限」）。"""

    def __init__(self, resolvers: dict[str, OutcomeResolver] | None = None,
                max_resolve_attempts: int = DEFAULT_MAX_RESOLVE_ATTEMPTS,
                event_client=None):
        self.resolvers = resolvers if resolvers is not None \
            else default_resolvers()
        self.max_resolve_attempts = max_resolve_attempts
        self.event_client = event_client if event_client is not None else RegisteredOutcomeEventClient()
        self._fail_counts: dict[str, int] = {}

    def _reset_for_tests(self) -> None:
        self._fail_counts.clear()

    async def _due_candidates(self, cdb, *, now: datetime,
                              limit: int) -> list[AgentDecision]:
        active_domains = tuple(domain for domain, resolver in self.resolvers.items()
                               if resolver is not None and domain != "*")
        eligible = [AgentDecision.domain.in_(active_domains)] if active_domains else []
        application_resolver = self.resolvers.get("*")
        if application_resolver is not None:
            try:
                scopes = await application_resolver.registered_scopes()
            except Exception:
                log.warning("registered outcome scopes unavailable")
                scopes = ()
            if scopes:
                eligible.append(tuple_(AgentDecision.tenant_id, AgentDecision.env,
                    AgentDecision.application_id).in_([(s.tenant_id, s.env, s.application_id) for s in scopes]))
        if not eligible:
            return []
        outcome_exists = (
            select(DecisionOutcome.id)
            .where(DecisionOutcome.decision_id == AgentDecision.id,
                   DecisionOutcome.window == WINDOW_PRIMARY)
            .exists())
        stmt = (
            select(AgentDecision)
            .where(AgentDecision.status.not_in(["rejected", "cancelled"]),
                   AgentDecision.acted_at.isnot(None),
                   or_(*eligible),
                   ~outcome_exists)
            .order_by(AgentDecision.acted_at)
            .limit(_CANDIDATE_SCAN_LIMIT))
        rows = (await cdb.scalars(stmt)).all()
        due = [d for d in rows if _settle_at(d) <= now]
        return due[:limit]

    async def _resolve_verdict(self, cdb, decision: AgentDecision, *,
                               now: datetime) -> _Verdict:
        """判 verdict；取数仍在重试窗口内时抛 ``_StillRetrying``（调用方
        据此跳过本轮，不落任何行）。"""
        resolver = self.resolvers.get(decision.domain) or self.resolvers.get("*")
        if resolver is None:
            # A missing application binding is configuration state, not a
            # measured outcome, even if baseline data is absent or the
            # observation window includes an exogenous shock.
            log.warning("outcome resolver not registered for domain=%s",
                        decision.domain)
            raise _StillRetrying
        resolved = None
        if getattr(resolver, "requires_observation", False):
            # Obtain an authorized owner observation before baseline/shock
            # shortcuts: neither can turn missing registration into a fact.
            try:
                resolved = await resolver.observe(decision, now=now)
            except ResolverError as exc:
                raise _StillRetrying from exc
        baseline = _baseline_value(decision)
        if baseline is None:
            return _Verdict(
                verdict="confounded", observed_delta=None,
                baseline_value=None, baseline_source="",
                observed_signal=decision.expected_signal,
                confounded_reason="baseline_missing",
                notes="决策快照未捕获 expected_signal 的决策时点值，"
                     "无反事实基线可比")

        shock_reason = await _active_shock(
            cdb, tenant_id=decision.tenant_id, env=decision.env,
            domain=decision.domain, window_start=decision.acted_at,
            window_end=now)
        if shock_reason:
            return _Verdict(
                verdict="confounded", observed_delta=None,
                baseline_value=baseline, baseline_source="history",
                observed_signal=decision.expected_signal,
                confounded_reason=shock_reason,
                notes=f"observation window 命中已注册外生冲击：{shock_reason}")

        try:
            if resolved is None:
                resolved = await resolver.observe(decision, now=now)
        except ResolverPendingError as exc:
            raise _StillRetrying from exc
        except ResolverError as exc:
            attempts = self._fail_counts.get(decision.id, 0) + 1
            self._fail_counts[decision.id] = attempts
            if attempts < self.max_resolve_attempts:
                raise _StillRetrying from exc
            self._fail_counts.pop(decision.id, None)
            return _Verdict(
                verdict="inconclusive", observed_delta=None,
                baseline_value=baseline, baseline_source="history",
                observed_signal=decision.expected_signal,
                confounded_reason="",
                notes=f"取数连续失败 {attempts} 次（上限 "
                     f"{self.max_resolve_attempts}）：{exc}")
        self._fail_counts.pop(decision.id, None)

        delta = resolved.value - baseline
        if resolved.spec is not None and not resolved.spec.is_detectable(delta):
            return _Verdict(
                verdict="inconclusive", observed_delta=delta,
                baseline_value=baseline, baseline_source="history",
                observed_signal=decision.expected_signal,
                confounded_reason="",
                notes="观测变化未超出信号噪声地板（min_detectable_effect）")

        verdict = _judge_hit_miss(decision, delta)
        notes = "" if verdict in ("hit", "miss") else \
            "expected_direction 未声明，无法判定 hit/miss"
        return _Verdict(
            verdict=verdict, observed_delta=delta, baseline_value=baseline,
            baseline_source="history", observed_signal=decision.expected_signal,
            confounded_reason="", notes=notes)

    async def _settle_one(self, cdb, decision: AgentDecision, *,
                          now: datetime) -> SettleOutcome | None:
        try:
            v = await self._resolve_verdict(cdb, decision, now=now)
        except _StillRetrying:
            return None

        metric_name, metric_version = await _registry_metric_identity(
            cdb, decision)
        outcome = DecisionOutcome(
            decision_id=decision.id, tenant_id=decision.tenant_id,
            application_id=getattr(decision, "application_id", "") or "",
            env=decision.env, window=WINDOW_PRIMARY,
            settle_at=_settle_at(decision), settled_at=now,
            observed_signal=v.observed_signal, observed_delta=v.observed_delta,
            baseline_value=v.baseline_value, baseline_source=v.baseline_source,
            verdict=v.verdict, confounded_reason=v.confounded_reason,
            feeds_rsi=v.feeds_rsi,
            correlation_version=1 if metric_name and metric_version > 0 else 0,
            metric_name=metric_name, metric_version=metric_version,
            source_signal_id="", notes=v.notes)
        cdb.add(outcome)
        try:
            await cdb.flush()
        except IntegrityError:
            # Unique(decision_id, window) 撞键：另一个进程/协程已经先结算了
            # 这条决策（重入幂等的最后一道防线，不是本模块的 bug）。
            await cdb.rollback()
            log.info("outcome settle race: decision %s already settled "
                     "elsewhere, skipping", decision.id)
            return None

        cdb.add(DecisionOutcomeEventOutbox(
            decision_id=decision.id, tenant_id=decision.tenant_id,
            event_type="decision.settled", aggregate_type="agent_decision",
            aggregate_id=decision.id, available_at=now,
            idempotency_key=(
                f"decision.settled:{decision.id}:{WINDOW_PRIMARY}"),
            payload=_settled_event_payload(decision, outcome)))
        await cdb.commit()

        await _backfill_trajectory(
            decision_id=decision.id, verdict=v.verdict,
            outcome_id=outcome.id, tenant_id=decision.tenant_id)
        return SettleOutcome(decision_id=decision.id, verdict=v.verdict,
                             feeds_rsi=v.feeds_rsi)

    async def _claim_due_events(self, *, now: datetime,
                                limit: int) -> list[dict]:
        """Atomically claim PLATFORM relay rows without holding a DB lock
        across the network call.  A crashed claim is recoverable after five
        minutes; the ERP receiver is idempotent, so an ambiguous response is
        safe to retry.
        """
        async with db_mod.session_for(PLATFORM) as cdb:
            await cdb.execute(update(DecisionOutcomeEventOutbox).where(
                DecisionOutcomeEventOutbox.status == "processing",
                DecisionOutcomeEventOutbox.locked_at.isnot(None),
                DecisionOutcomeEventOutbox.locked_at < now - timedelta(minutes=5),
            ).values(status="failed", locked_at=None, available_at=now))
            rows = (await cdb.scalars(
                select(DecisionOutcomeEventOutbox).where(
                    DecisionOutcomeEventOutbox.status.in_(["pending", "failed"]),
                    DecisionOutcomeEventOutbox.available_at <= now,
                    DecisionOutcomeEventOutbox.attempts
                    < DecisionOutcomeEventOutbox.max_attempts,
                ).with_for_update(skip_locked=True)
                .order_by(DecisionOutcomeEventOutbox.created_at)
                .limit(limit))).all()
            claims: list[dict] = []
            for row in rows:
                decision = await cdb.scalar(select(AgentDecision).where(
                    AgentDecision.id == row.decision_id, AgentDecision.tenant_id == row.tenant_id))
                row.status = "processing"
                row.attempts += 1
                row.locked_at = now
                claims.append({
                    "id": row.id, "tenant_id": row.tenant_id,
                    "decision_id": row.decision_id,
                    "idempotency_key": row.idempotency_key,
                    "payload": dict(row.payload or {}),
                    "application_id": decision.application_id if decision else "",
                    "env": decision.env if decision else "",
                })
            await cdb.commit()
            return claims

    async def _finish_event_delivery(self, *, event_id: str, ok: bool,
                                     error: str, now: datetime) -> None:
        async with db_mod.session_for(PLATFORM) as cdb:
            row = await cdb.scalar(select(DecisionOutcomeEventOutbox).where(
                DecisionOutcomeEventOutbox.id == event_id).with_for_update())
            if row is None or row.status != "processing":
                return
            row.locked_at = None
            if ok:
                row.status = "sent"
                row.sent_at = now
                row.last_error = ""
            else:
                row.last_error = error[:2000]
                if row.attempts >= row.max_attempts:
                    row.status = "dead"
                else:
                    row.status = "failed"
                    delay = min(2 ** max(row.attempts - 1, 0), 300)
                    row.available_at = now + timedelta(seconds=delay)
            await cdb.commit()

    async def deliver_pending_events(self, *, now: datetime | None = None,
                                     limit: int = 100) -> int:
        """Deliver claimed outcome events through the DTO-only ERP client."""
        now = now or datetime.utcnow()
        if self.event_client is None:
            log.debug("erp_events_client unavailable; skipping outcome event delivery")
            return 0
        claims = await self._claim_due_events(now=now, limit=limit)
        delivered = 0
        for claim in claims:
            try:
                scope = {}
                if getattr(self.event_client, "application_scoped", False):
                    if not claim["application_id"] or claim["env"] != claim["payload"].get("env"):
                        raise RuntimeError("outcome decision application scope unavailable")
                    scope = {"application_id": claim["application_id"], "env": claim["env"]}
                accepted = await self.event_client.enqueue_decision_settled(
                    tenant_id=claim["tenant_id"],
                    decision_id=claim["decision_id"],
                    idempotency_key=claim["idempotency_key"],
                    payload=claim["payload"], **scope)
                if not accepted:
                    raise RuntimeError("ERP event authority rejected outcome")
            except Exception as exc:  # noqa: BLE001 - durable retry boundary
                log.warning("outcome event delivery failed for %s: %s",
                            claim["decision_id"], exc)
                await self._finish_event_delivery(
                    event_id=claim["id"], ok=False, error=str(exc), now=now)
            else:
                delivered += 1
                await self._finish_event_delivery(
                    event_id=claim["id"], ok=True, error="", now=now)
        return delivered

    async def run_once(self, *, now: datetime | None = None,
                       batch_limit: int = DEFAULT_BATCH_LIMIT
                       ) -> SettleBatchResult:
        """跑一轮：扫候选 → 逐条判定 → 落库/发事件。每条决策独立事务，
        互不牵连（见模块 docstring「幂等与批量语义」）。"""
        now = now or datetime.utcnow()
        async with db_mod.session_for(PLATFORM) as cdb:
            candidates = await self._due_candidates(
                cdb, now=now, limit=batch_limit)
            result = SettleBatchResult(
                candidates=len(candidates),
                capped=len(candidates) >= batch_limit)
            for decision in candidates:
                settled = await self._settle_one(cdb, decision, now=now)
                if settled is None:
                    result.still_retrying += 1
                else:
                    result.settled.append(settled)
        return result


def _settled_event_payload(decision: AgentDecision,
                           outcome: DecisionOutcome) -> dict:
    """``decision.settled`` 事件体——见模块 docstring「H2 冻结物」。"""
    return {
        # ---- H2 冻结字段（8，consumer 可依赖） ----
        "decision_id": decision.id,
        "window": outcome.window,
        "verdict": outcome.verdict,
        "observed_delta": outcome.observed_delta,
        "baseline_value": outcome.baseline_value,
        "feeds_rsi": outcome.feeds_rsi,
        "env": outcome.env,
        "tenant_id": outcome.tenant_id,
        # ---- 非冻结补充字段（调试/下游便利，可能变更） ----
        "domain": decision.domain,
        "playbook_id": decision.playbook_id,
        "observed_signal": outcome.observed_signal,
        "confounded_reason": outcome.confounded_reason,
        "correlation_version": int(outcome.correlation_version or 0),
        "metric_name": outcome.metric_name or "",
        "metric_version": int(outcome.metric_version or 0),
        "source_signal_id": outcome.source_signal_id or "",
        "settled_at": outcome.settled_at.isoformat()
        if outcome.settled_at else "",
    }


async def _backfill_trajectory(decision_id: str, verdict: str, *,
                               outcome_id: str, tenant_id: str) -> None:
    """回填同 ``decision_id`` 的 ``AgentTrajectory.outcome_verdict``，并
    搭车写一条 ``Outcome -> Decision`` 血缘边（3A6-1 首批写入方①，H8）。

    独立 PLATFORM 会话、独立事务——``agent_trajectories`` 与
    ``agent_decisions``/``decision_outcomes`` 不同库（db_bindings.py），
    没有跨库事务可言；``lineage_edges`` 同随 PLATFORM 库（见
    ``app.domain.lineage_models`` 模块 docstring「表归属」一节），本函数
    已经开着一个 PLATFORM 会话去做轨迹回填，血缘边搭这趟车同一事务一并
    提交，不额外开连接。两个写入（轨迹回填 + 血缘边）共享同一次
    ``commit``：``record_edge`` 内部用 SAVEPOINT 吸收唯一约束冲突（见
    ``agent.intelligence.lineage`` 模块 docstring），不会因为边已存在就
    连累轨迹回填一起回滚。

    整体仍是 best-effort：失败只记日志，不回滚已经成功的结算写入——
    outcome 行本身才是权威结论，轨迹回填与血缘边都只是它的衍生投影，
    晚一点点不影响 ``decision_outcomes`` 的正确性（与
    ``_capture_rejection_eval_case`` 同一取舍）。
    """
    from sqlalchemy import update
    try:
        async with db_mod.session_for(PLATFORM) as pdb:
            await pdb.execute(
                update(AgentTrajectory)
                .where(AgentTrajectory.decision_id == decision_id)
                .values(outcome_verdict=verdict))
            await record_edge(
                pdb, tenant_id=tenant_id, src_type="outcome",
                src_id=outcome_id, dst_type="decision", dst_id=decision_id,
                edge_type=EdgeType.OUTCOME_TO_DECISION)
            await pdb.commit()
    except Exception:  # noqa: BLE001 —— 回填失败不能反过来污染已成功的结算
        log.exception("trajectory outcome_verdict backfill / lineage edge "
                     "failed decision=%s", decision_id)


# ---------------------------------------------------------------- 调度接线

_settler: OutcomeSettler | None = None


def get_outcome_settler() -> OutcomeSettler:
    global _settler
    if _settler is None:
        _settler = OutcomeSettler()
    return _settler


async def run_outcome_settler_tick() -> SettleBatchResult | None:
    """一次完整结算轮次；flag 关闭时直接返回 None，不碰数据库——与
    ``guard_metrics_job.run_guard_metrics_tick`` 同一「关掉就是真关掉」
    的纪律。"""
    if not settings.OUTCOME_SETTLER_ENABLED:
        return None
    settler = get_outcome_settler()
    # Drain old relay rows first so a resolver/database failure in this tick
    # cannot starve already committed events.  Drain once more afterwards to
    # make newly settled outcomes visible without waiting another interval.
    try:
        await settler.deliver_pending_events()
    except Exception:  # noqa: BLE001 - settlement must remain independently live
        log.exception("outcome event relay pre-drain failed")
    result = await settler.run_once()
    try:
        await settler.deliver_pending_events()
    except Exception:  # noqa: BLE001
        log.exception("outcome event relay post-drain failed")
    if result.capped:
        log.warning(
            "outcome settler hit batch limit (%d candidates) — "
            "backlog likely growing faster than settle rate",
            result.candidates)
    from thor.platform_services.pipeline_health import beat
    try:
        await beat("outcome_settler")
    except Exception:  # noqa: BLE001 —— 心跳失败不该打断结算本身
        log.exception("outcome settler heartbeat failed")
    return result


async def outcome_settler_loop() -> None:
    """常驻循环：``OUTCOME_SETTLER_INTERVAL_SEC``（默认 300s）跑一轮。"""
    interval = max(settings.OUTCOME_SETTLER_INTERVAL_SEC, 1)
    while True:
        try:
            await run_outcome_settler_tick()
        except Exception:  # noqa: BLE001
            log.exception("outcome settler tick failed")
        await asyncio.sleep(interval)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次。"""
    registry.register(registry.Job(
        name="outcome_settler_timer", fn=outcome_settler_loop,
        kind="background"))


register()
