"""GuardTarget 持久化 + 外生冲击持久化（三期 3A0-8b，3A0-8 验收发现的收尾）。

背景（``docs/phase3/batch3A-plan.md`` §2.3 TASK 3A0-8b）：3A0-8 交付的
``scheduling.guard_metrics_job`` 定时器执行引擎是对的，但它消费的
``GuardTarget`` 注册表是进程内存态——apply 发生在 worker 进程，定时器跑在
scheduler 进程，两者互不可见，导致定时器每轮实际评估数恒为 0（3A0-8 报告
原话：「当前没有任何生产调用方调用它」）。本模块补上那张缺失的表，让
「apply 成功」这件事能跨进程被定时器看到。

**engine 纯度边界**：本模块只 import ``agent.engine.*`` 里的纯数据类型
（``ApplyResult``/``TextApplyResult``/``StructureApplyResult``/
``ToolCodeApplyResult``/``Playbook``/``ToolSpec``/``GuardMetric`` 等
frozen dataclass），不反向被引擎 import——方向与
``app.infra.rsi_deployment_repo``（F-20 系列的既有先例）完全一致：引擎
声明「数据长什么样」，本模块负责「这些数据怎么进出数据库」。

== 序列化策略：为什么只存"回滚位"用得到的字段，不存整份 ApplyResult ===

``engine.rsi.rollback.execute_rollback`` 真正读取的字段只有：``applied``
/``reason`` + 按层级各一个回滚位字段（L-A ``old_playbook``；L-C
``change``/``rollback``；L-B ``rollback_to_version``；L-D
``change``/``rollback``）。``eval_report``/``gate_report``/``new_playbook``
这些字段回滚路径完全不读——``test_guard_metrics_timer.py`` 既有测试早就
用 ``eval_report=None`` 构造过 ``ApplyResult``（dataclass 不做运行时类型
强制），证明这条捷径是安全的。所以持久化时只序列化"重建一个能通过
``rollback.py`` 类型分派（``isinstance``/``type()`` 匹配）且回滚位数据
真实完整"的最小 ApplyResult，其余字段一律填 ``None``——不是偷懒，是不
存那些永远用不到、且难以正确序列化（``SuiteReport``/``ChangeGateReport``
内部又嵌套 ``EvalCase``/``Snapshot`` 等更深层对象）的字段。

L-C/L-D 的"回滚位"（``PlaybookStructureChange``/``ToolCodeChange``）在
构造期会重新校验谱系一致性（version+1、id 相同、结构 diff 非空等）——
这些校验在 apply 成功的那一刻已经通过一次，用同一份数据重建必然再次通过，
不是"重新决定能不能上线"，只是把当初已经验证过的值原样搬回内存对象。

== metric_source 为什么不能直接持久化 ============================

``execution.guard_rollback_hook.MetricSource`` 是一个 async 可调用对象
（"怎么取当前指标值"），不是数据，序列化不了。持久化的是
``metric_source_kind``（一个字符串标签）+ ``metric_source_config_json``
（重建这个 kind 需要的参数）+ ``baseline_json``（**注册时刻**捕获的基线
快照——守护指标的 baseline 本来就该是"部署那一刻"的值，而不是评估时刻
现造的，这本身是持久化顺带修正的一个正确性提升）。真正把 kind 字符串
换成可调用对象是 ``scheduling.guard_metrics_job`` 的
``register_metric_source_kind``/``_build_metric_source`` 的职责（那是运行时
拼装，不是本模块该管的数据形状）。

== apply 接线点为什么落在这里而不是四条 packs/commerce round 文件里各写一份

``register_guard_target_for_apply`` 是唯一的持久化入口：四条 apply 通路
的 round 文件（rsi_round.py/prompt_variants.py/structure_rsi_round.py/
sandbox_bridge_round.py）在 apply 成功后只需要调用这一个函数（外加各自
domain 侧的 metrics/baseline 决策），不需要各自知道 ORM 模型、序列化格式、
best-effort 写入语义——"侵入最小、四条路一次覆盖"体现在这一处收口。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, JSON, String, UniqueConstraint, select, update
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid
from thor.engine.contracts import (ApprovalRule, CandidateAction, Compensation,
                                  CostHint, ExpectedEffect, Expr, Playbook,
                                  Rollback, ToolSpec, Trigger)
from thor.engine.rsi.apply import ApplyResult
from thor.engine.rsi.code_path import ToolCodeApplyResult, ToolCodeChange, ToolRollback
from thor.engine.rsi.guard_metrics import GuardMetric
from thor.engine.rsi.rollback import AnyApplyResult
from thor.engine.rsi.structure_path import PlaybookStructureChange, StructureApplyResult
from thor.engine.rsi.text_path import PromptVariant, TextApplyResult
from thor_platform import db as db_mod
from thor_platform.db_bindings import PLATFORM

log = logging.getLogger("guard-models")

STATUS_ACTIVE = "active"
STATUS_ROLLED_BACK = "rolled_back"
STATUS_EXPIRED = "expired"

_LEVEL_OF: dict[type, str] = {
    ApplyResult: "L-A", TextApplyResult: "L-B",
    StructureApplyResult: "L-C", ToolCodeApplyResult: "L-D",
}


def guard_level_of(apply_result: AnyApplyResult) -> str:
    level = _LEVEL_OF.get(type(apply_result))
    if level is None:
        raise ValueError(
            f"unrecognized apply result type {type(apply_result)!r} — guard "
            "target persistence only knows the four narrow-path result types")
    return level


# ---------------------------------------------------------------- ORM 模型

class GuardTargetRecord(Base):
    """一次「已部署对象」该怎么盯防的登记——``scheduling.guard_metrics_job.
    GuardTarget``（进程内 dataclass）的持久化落地。``(env, target_id)``
    唯一：重复注册视为「这个对象又部署了一次新版本」，用新登记覆盖旧的
    （与内存版 ``register_guard_target`` 同一语义，见
    ``record_guard_target`` 的 upsert 实现）。
    """

    __tablename__ = "guard_targets"
    __table_args__ = (
        UniqueConstraint("env", "target_id", name="uq_guard_targets_env_target"),
        Index("ix_guard_targets_status_expires", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    env: Mapped[str] = mapped_column(String(16))
    tenant_id: Mapped[str] = mapped_column(String(36), default="")
    target_id: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(8))
    apply_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    metric_source_kind: Mapped[str] = mapped_column(String(64), default="")
    metric_source_config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    baseline_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default=STATUS_ACTIVE)
    registered_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class ExogenousShockRecord(Base):
    """已知外生冲击窗口的持久化落地——``intelligence.outcome.settler.
    ExogenousShock`` 进程内注册表的同款「零调用方」问题在此一并处理。

    命名说明（与任务原始措辞的偏差，如实记录）：`docs/phase3/batch3A-plan.md`
    3A0-8b 任务行给的列名是「tenant_id/env/signal/start/end/reason」，
    但 ``settler.py`` 现有的匹配逻辑（``_active_shock``）一直是按
    ``AgentDecision.domain`` 匹配，不是按某个具体 signal 名——若真按
    "signal" 建列，持久化路径与既有内存路径的匹配语义就会分叉成两套。
    这里选择让列名对齐既有匹配键（``domain``），保留内存注册表
    （``ExogenousShock.domain``）与本表完全同构，只是叠加 tenant_id/env
    两列做更细粒度隔离（严格来说是收紧，不会引入误判）。
    """

    __tablename__ = "exogenous_shocks"
    __table_args__ = (
        Index("ix_exogenous_shocks_env_domain_window",
              "env", "domain", "starts_at", "ends_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="")
    env: Mapped[str] = mapped_column(String(16))
    domain: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(200))
    starts_at: Mapped[datetime] = mapped_column(DateTime)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ------------------------------------------------------- Expr / Playbook 序列化

def _expr_source(e: Expr | None) -> str | None:
    return e.source if e is not None else None


def _expr_from_source(s: str | None) -> Expr | None:
    return Expr.compile(s) if s is not None else None


def _playbook_to_json(pb: Playbook) -> dict:
    return {
        "id": pb.id, "version": pb.version, "domain": pb.domain,
        "trigger": {"signal": pb.trigger.signal,
                   "condition": pb.trigger.condition.source},
        "activation_lag": pb.activation_lag,
        "observation_window": pb.observation_window,
        "attribution": pb.attribution,
        "candidate_actions": [
            {"tool": a.tool, "version": a.version, "param_space": a.param_space}
            for a in pb.candidate_actions],
        "expected_effect": {
            "signal": pb.expected_effect.signal,
            "direction": pb.expected_effect.direction,
            "min_delta": pb.expected_effect.min_delta},
        "guards": [g.source for g in pb.guards],
        "rollback": ({"tool": pb.rollback.tool, "params": pb.rollback.params}
                     if pb.rollback is not None else None),
    }


def _playbook_from_json(d: dict) -> Playbook:
    trigger = Trigger(signal=d["trigger"]["signal"],
                      condition=Expr.compile(d["trigger"]["condition"]))
    candidate_actions = tuple(
        CandidateAction(tool=a["tool"], version=a.get("version", 1),
                        param_space=a.get("param_space") or {})
        for a in d["candidate_actions"])
    expected_effect = ExpectedEffect(**d["expected_effect"])
    guards = tuple(Expr.compile(g) for g in (d.get("guards") or ()))
    rb = d.get("rollback")
    rollback = (Rollback(tool=rb["tool"], params=rb.get("params") or {})
               if rb else None)
    return Playbook(
        id=d["id"], version=d["version"], domain=d["domain"], trigger=trigger,
        activation_lag=d["activation_lag"],
        observation_window=d["observation_window"], attribution=d["attribution"],
        candidate_actions=candidate_actions, expected_effect=expected_effect,
        guards=guards, rollback=rollback)


def _tool_to_json(t: ToolSpec) -> dict:
    return {
        "name": t.name, "version": t.version, "domain": t.domain,
        "description": t.description, "input_schema": t.input_schema,
        "output_schema": t.output_schema, "risk": t.risk,
        "approval": {"always": t.approval.always,
                    "when": _expr_source(t.approval.when),
                    "approver_role": t.approval.approver_role},
        "reversibility": t.reversibility, "idempotency_key": t.idempotency_key,
        "compensation": ({"tool": t.compensation.tool,
                         "arg_mapping": t.compensation.arg_mapping}
                        if t.compensation is not None else None),
        "preview": t.preview, "effect_signals": list(t.effect_signals),
        "cost": ({"money_cents": t.cost.money_cents, "quota": t.cost.quota,
                 "latency_ms_p50": t.cost.latency_ms_p50}
                if t.cost is not None else None),
    }


def _tool_from_json(d: dict) -> ToolSpec:
    approval_d = d["approval"]
    approval = ApprovalRule(
        always=approval_d.get("always", False),
        when=_expr_from_source(approval_d.get("when")),
        approver_role=approval_d.get("approver_role", "tenant_admin"))
    comp_d = d.get("compensation")
    compensation = (Compensation(tool=comp_d["tool"],
                                arg_mapping=comp_d.get("arg_mapping") or {})
                    if comp_d else None)
    cost_d = d.get("cost")
    cost = CostHint(**cost_d) if cost_d else None
    return ToolSpec(
        name=d["name"], version=d["version"], domain=d["domain"],
        description=d["description"], input_schema=d["input_schema"],
        output_schema=d["output_schema"], risk=d["risk"], approval=approval,
        reversibility=d["reversibility"], idempotency_key=d["idempotency_key"],
        compensation=compensation, preview=d.get("preview"),
        effect_signals=tuple(d.get("effect_signals") or ()), cost=cost)


def _variant_to_json(v: PromptVariant) -> dict:
    return {"prompt_id": v.prompt_id, "version": v.version, "text": v.text,
           "parent_version": v.parent_version}


def _variant_from_json(d: dict) -> PromptVariant:
    return PromptVariant(prompt_id=d["prompt_id"], version=d["version"],
                         text=d["text"], parent_version=d["parent_version"])


# --------------------------------------------------- AnyApplyResult 序列化

def serialize_apply_result(apply_result: AnyApplyResult) -> dict:
    """把一次成功的 apply 结果压成"回滚够用"的最小 JSON（见模块 docstring
    「序列化策略」）。``apply_result.applied`` 必须为真——没真的部署过就
    没有回滚位可存，同 ``rollback._rollback_position`` 的 fail-loud 哲学。
    """
    if not apply_result.applied:
        raise ValueError(
            "cannot persist a guard target for an apply_result with "
            "applied=False — there is no rollback position to guard")
    if isinstance(apply_result, ApplyResult):
        return {"old_playbook": _playbook_to_json(apply_result.old_playbook)}
    if isinstance(apply_result, TextApplyResult):
        return {"variant": _variant_to_json(apply_result.variant),
               "rollback_to_version": apply_result.rollback_to_version}
    if isinstance(apply_result, StructureApplyResult):
        return {
            "old_playbook": _playbook_to_json(apply_result.change.old_playbook),
            "new_playbook": _playbook_to_json(apply_result.change.new_playbook)}
    if isinstance(apply_result, ToolCodeApplyResult):
        old_tool = apply_result.change.old_tool
        return {"new_tool": _tool_to_json(apply_result.change.new_tool),
               "old_tool": _tool_to_json(old_tool) if old_tool is not None else None}
    raise ValueError(f"unrecognized apply result type {type(apply_result)!r}")


def deserialize_apply_result(level: str, payload: dict) -> AnyApplyResult:
    """``serialize_apply_result`` 的逆过程。重建出的对象 ``applied`` 恒为
    ``True``、``eval_report``/``gate_report``/``new_playbook`` 恒为
    ``None``——回滚路径不读这些字段（见模块 docstring）。构造期校验
    （``PlaybookStructureChange``/``ToolCodeChange`` 的谱系一致性检查）用
    的是当初 apply 成功时已经验证过的同一份数据，必然再次通过；如果失败，
    说明持久化的数据本身已损坏，异常应该冒泡给调用方按「反序列化失败」
    处理，不在此吞掉。
    """
    if level == "L-A":
        old_playbook = _playbook_from_json(payload["old_playbook"])
        return ApplyResult(applied=True, reason="applied",
                           old_playbook=old_playbook, new_playbook=None,
                           eval_report=None)
    if level == "L-B":
        variant = _variant_from_json(payload["variant"])
        return TextApplyResult(
            applied=True, reason="applied", variant=variant, gate_report=None,
            rollback_to_version=payload["rollback_to_version"])
    if level == "L-C":
        old_pb = _playbook_from_json(payload["old_playbook"])
        new_pb = _playbook_from_json(payload["new_playbook"])
        change = PlaybookStructureChange(old_playbook=old_pb, new_playbook=new_pb)
        return StructureApplyResult(
            applied=True, reason="applied", change=change, gate_report=None,
            rollback=change.old_playbook)
    if level == "L-D":
        new_tool = _tool_from_json(payload["new_tool"])
        old_tool_d = payload.get("old_tool")
        old_tool = _tool_from_json(old_tool_d) if old_tool_d else None
        change = ToolCodeChange(new_tool=new_tool, old_tool=old_tool)
        rollback = (ToolRollback.restore(old_tool) if old_tool is not None
                   else ToolRollback.deregister(new_tool.name))
        return ToolCodeApplyResult(
            applied=True, reason="applied", change=change, gate_report=None,
            rollback=rollback)
    raise ValueError(f"unknown guard target level {level!r}")


def serialize_guard_metrics(metrics: tuple[GuardMetric, ...] | None
                            ) -> list | None:
    if metrics is None:
        return None
    return [{"signal": m.signal, "healthy_direction": m.healthy_direction,
            "max_degradation": m.max_degradation} for m in metrics]


def deserialize_guard_metrics(data: list | None
                              ) -> tuple[GuardMetric, ...] | None:
    if data is None:
        return None
    return tuple(GuardMetric(**m) for m in data)


# ---------------------------------------------------------------- 持久化 I/O

async def record_guard_target(
        session, *, env: str, tenant_id: str, target_id: str,
        apply_result: AnyApplyResult,
        metrics: tuple[GuardMetric, ...] | None,
        metric_source_kind: str, metric_source_config: dict,
        baseline: dict, expires_at: datetime,
        registered_at: datetime | None = None) -> GuardTargetRecord:
    """写一行 ``guard_targets``。``(env, target_id)`` upsert：已存在就地
    覆盖并把 status 重置为 active（这次部署取代了上一次的登记，语义与
    ``scheduling.guard_metrics_job.register_guard_target`` 的内存版本
    完全对齐），不存在则新建。调用方负责 ``commit``（本函数只
    ``flush``，与仓库里其它 service 层函数——如
    ``version_models.write_playbook_version``——同一约定）。
    """
    level = guard_level_of(apply_result)
    payload = serialize_apply_result(apply_result)
    ts = registered_at or datetime.utcnow()

    existing = (await session.execute(select(GuardTargetRecord).where(
        GuardTargetRecord.env == env,
        GuardTargetRecord.target_id == target_id))).scalar_one_or_none()
    if existing is not None:
        existing.tenant_id = tenant_id
        existing.level = level
        existing.apply_result_json = payload
        existing.metrics_json = serialize_guard_metrics(metrics)
        existing.metric_source_kind = metric_source_kind
        existing.metric_source_config_json = metric_source_config
        existing.baseline_json = baseline
        existing.status = STATUS_ACTIVE
        existing.registered_at = ts
        existing.expires_at = expires_at
        await session.flush()
        return existing

    row = GuardTargetRecord(
        env=env, tenant_id=tenant_id, target_id=target_id, level=level,
        apply_result_json=payload, metrics_json=serialize_guard_metrics(metrics),
        metric_source_kind=metric_source_kind,
        metric_source_config_json=metric_source_config, baseline_json=baseline,
        status=STATUS_ACTIVE, registered_at=ts, expires_at=expires_at)
    session.add(row)
    await session.flush()
    return row


async def register_guard_target_for_apply(
        apply_result: AnyApplyResult, *, env: str, target_id: str,
        playbook: Playbook, tenant_id: str = "",
        metrics: tuple[GuardMetric, ...] | None = None,
        metric_source_kind: str = "", metric_source_config: dict | None = None,
        baseline: dict | None = None) -> None:
    """apply 成功后的一站式登记入口——四条 packs/commerce round 文件的
    接线点直接调用本函数,不需要各自管理数据库会话。

    ``applied=False`` 直接跳过（不是这次部署的错误，只是没有可盯防的
    回滚位）。**best-effort**：持久化失败（连接问题/表未迁移/序列化
    异常等）只记警告日志，绝不让已经成功的 apply 反过来失败或回滚——
    与 ``intelligence.outcome.settler._backfill_trajectory`` 同一取舍
    （次要副作用的失败不得污染已经成功的主请求）。失去这次登记的唯一
    代价是这个部署本轮不会被守护指标定时器盯防，不是数据损坏或状态不
    一致。

    ``expires_at`` = 注册时刻 + ``playbook.settle_offset_seconds``——
    与 pacing 的 observation window 同一语义：观测窗过了，定时器不再
    评估这个部署（任务原文用词）。
    """
    if not apply_result.applied:
        return
    from datetime import timedelta
    expires_at = datetime.utcnow() + timedelta(
        seconds=playbook.settle_offset_seconds)
    try:
        async with db_mod.session_for(PLATFORM) as session:
            await record_guard_target(
                session, env=env, tenant_id=tenant_id, target_id=target_id,
                apply_result=apply_result, metrics=metrics,
                metric_source_kind=metric_source_kind,
                metric_source_config=metric_source_config or {},
                baseline=baseline or {}, expires_at=expires_at)
            await session.commit()
    except Exception:  # noqa: BLE001 —— 见上方 docstring："best-effort"
        log.warning(
            "failed to persist guard target env=%s target=%s — the apply "
            "itself already succeeded and is unaffected; this deployment "
            "just will not be guarded until the next successful "
            "registration", env, target_id, exc_info=True)


async def load_and_sweep_active_guard_targets(
        session, *, now: datetime) -> list[GuardTargetRecord]:
    """取全部 ``status=active`` 且未过期的行；顺带把本轮发现已过期的
    active 行翻成 ``status=expired``（同一次查询里完成，省一轮往返）。
    调用方负责 ``commit``。
    """
    rows = (await session.scalars(select(GuardTargetRecord).where(
        GuardTargetRecord.status == STATUS_ACTIVE))).all()
    valid: list[GuardTargetRecord] = []
    expired: list[GuardTargetRecord] = []
    for row in rows:
        (expired if row.expires_at <= now else valid).append(row)
    for row in expired:
        row.status = STATUS_EXPIRED
    if expired:
        await session.flush()
    return valid


async def mark_guard_target_rolled_back(session, *, env: str,
                                        target_id: str) -> int:
    """回滚成功后把这一行标 ``status=rolled_back``——它不再需要被评估
    （已经切回去了）。返回受影响行数：0 表示这个 (env, target_id) 没有
    对应的持久化行（比如纯内存注册的测试 target），调用方可据此判断是
    否需要额外处理，但通常无需处理（这是预期情形，不是错误）。
    """
    result = await session.execute(update(GuardTargetRecord).where(
        GuardTargetRecord.env == env, GuardTargetRecord.target_id == target_id
    ).values(status=STATUS_ROLLED_BACK))
    return result.rowcount or 0


async def active_exogenous_shock_reason(
        session, *, tenant_id: str, env: str, domain: str,
        window_start: datetime, window_end: datetime) -> str:
    """settler.py 的持久化外生冲击查询：命中窗口重叠的行返回其
    ``reason``（取最近登记的一条），未命中返回空串。``tenant_id`` 匹配
    既接受精确匹配也接受通配（空字符串——运维登记「全平台」冲击时用）。
    """
    stmt = select(ExogenousShockRecord).where(
        ExogenousShockRecord.env == env,
        ExogenousShockRecord.tenant_id.in_({tenant_id, ""}),
        ExogenousShockRecord.domain == domain,
        ExogenousShockRecord.starts_at <= window_end,
        ExogenousShockRecord.ends_at >= window_start,
    ).order_by(ExogenousShockRecord.starts_at.desc()).limit(1)
    row = (await session.scalars(stmt)).first()
    return row.reason if row is not None else ""
