import asyncio
import json
import logging
from datetime import datetime

from sqlalchemy import func, select

from app.config import settings
from app.engine.contracts import Snapshot
from app.engine.harness.evidence import (CriticObjection, EvidenceRecord,
                                         ToolCallEvidence)
from app.engine.loop import critic as loop_critic
from app.engine.loop import termination as loop_termination
from app.domain.models import (ApprovalRequest, ApprovalStatus, Message, Run,
                               RunEvent, RunStatus, Skill)
from app.execution.pause import PauseController
from app.execution.run_statemachine import (StaleTransition, TERMINAL,
                                            transition)
from app.execution.session_discipline import SessionDiscipline
from app.infra.db import tenant_session
from app.infra.redis_client import redis_client
from app.observability.tracing import tracer
from app.platform_services.cost_timeseries import CostTimeseries
from app.platform_services.policy import PolicyService
from app.platform_services.usage import UsageMeter
from app.platform_services.billing import BillingService
from agent.runtime.agents import AgentRegistry
from app.runtime.approval import ApprovalService
from app.runtime.budget import BudgetExceeded, BudgetGuard
from app.runtime.guardrails import GuardrailBlocked, Guardrails
from app.runtime.model_router import ModelRouter
from app.runtime.sandbox import SandboxManager
from agent.runtime.state import StateService, load_checkpoint, save_checkpoint, Checkpoint
from agent.runtime.tools import ToolContext, ToolRegistry
from agent.memory.service import MemoryService

log = logging.getLogger("runner")

DEFAULT_SYSTEM_PROMPT = """You are an AI agent on a multi-tenant platform.
Rules:
1. You only make DECISIONS; all actions must go through tools.
2. Never fabricate tool results. If a tool fails, report honestly.
3. Commands run inside an isolated sandbox; produced files become artifacts.
"""


# LOOP_ENGINE_PARALLEL_TOOLS 白名单：批次F wave-7 任务Q 挪到
# execution/agent_loop_common.py 作为 workflow.py 与 runner.py 共享的
# 常量（原定义/核对来源见那边的注释），这里只 import，避免两条路径的
# 白名单各自维护一份、悄悄漂移。
from app.execution.agent_loop_common import PARALLEL_SAFE_TOOLS as _PARALLEL_SAFE_TOOLS


# ============================================================================
# 批次F wave-7 任务R 子任务1：结构化证据链接线（docs/phase2/plan.md §2.3）。
# engine/harness/evidence.py 的 EvidenceRecord/ToolCallEvidence/CriticObjection
# 形状已钉死，这里只做"接线"——把 _agent_loop 每轮已经产生的真实信息拼装
# 成证据对象，落一条 RunEvent，全程受 LOOP_ENGINE_EVIDENCE_ENABLED 门控
# （默认 False = 零行为变化，见 config.py 对应注释）。
# ============================================================================

# agent.runtime.tools.ToolDef（Runner 实际使用的运行时工具注册表）没有
# engine.contracts.ToolSpec 那样的显式版本号语义——诚实处理：不编造版本
# 追踪能力，统一记 1；若未来 ToolDef 引入真实版本号，这里要跟着换成真实值，
# 不能让这个常量长期冒充"真的在追踪版本"。
_EVIDENCE_TOOL_VERSION = 1

# Snapshot.objective_id 在 Runner 这一层没有对应的领域目标 id 概念（Runner
# 跑的是 agent 配置驱动的对话循环，不是 engine 侧的 playbook/objective
# 体系）。用一个显式的、一眼能看出"这是接线层承认的语义缺口"的哨兵值，
# 而不是编一个假的 objective id 或留空字符串糊弄过去。
_EVIDENCE_NO_OBJECTIVE = "unset:runner-has-no-domain-objective"


def _evidence_result_dict(output: str) -> dict:
    """工具输出是字符串（多数是 JSON dumps，但不保证）；
    ToolCallEvidence.result 要求 dict|None。尽力解析成 dict，解析不出来时
    诚实地把原始字符串包一层，而不是丢弃信息或伪造结构。"""
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError):
        return {"raw": output}
    if isinstance(parsed, dict):
        return parsed
    return {"value": parsed}


class _TurnEvidenceCollector:
    """接线专用的可变容器：收集"一轮决策"内的工具调用证据与 Critic 判定，
    用完即弃——不是 engine.harness.evidence 里那些不可变值对象本身，只是
    组装 EvidenceRecord 前的临时脚手架。

    用显式参数传递（而不是 ``self.xxx`` 实例状态）是因为 ``_execute_tool``
    也被 ``_run_sub_agent`` 复用：子agent 内部触发的工具调用是它自己的
    嵌套决策循环，不该被记进父决策轮的证据里。不传 collector（默认
    ``None``）时 ``_execute_tool``/``_execute_tools_parallel``/``_run_critic``
    里所有证据收集分支整体跳过，行为与接线前完全一致——这也是
    ``_run_sub_agent`` 调 ``_execute_tool`` 时不传 collector 的原因。

    ``critic_ran``/``critic_objection`` 的折叠规则（记在这里而不是分散在
    调用点）：Critic 的判定粒度是"每次高风险工具调用"，EvidenceRecord 的
    critic 槽位粒度是"每决策轮一条"。本轮只要有任意一次调用真的跑过
    Critic（``_run_critic`` 被调用），``critic_ran`` 就记 True；若其中任意
    一次给出了反对意见，取本轮遇到的第一条反对意见填进 ``critic_objection``
    （EvidenceRecord 的 critic 槽位设计上就不支持"这轮有多条反对"，所以
    这里必须做取舍，选"第一条"而不是"最后一条"或"合并"，因为反对意见一
    出现该次调用就已经被拦下、不会再有后续同轮调用被放行到执行）。
    Critic "不可用"（模型故障/解析失败，见 loop/critic.py 的
    ``CriticVerdict.available``）这一态在 evidence.py 的三态模型里没有独立
    槽位——只能记 critic_ran=True、critic=None，与"跑过、无异议放行"在
    证据序列化面上不可区分。这是 evidence.py 现有形状本身的表达力上限，
    不是接线层能修的（engine/** 本次任务只读，形状不合适已在任务报告里
    提出，不在这里动手改形状）。
    """

    def __init__(self) -> None:
        self.tool_calls: list[ToolCallEvidence] = []
        self.critic_ran: bool = False
        self.critic_objection: CriticObjection | None = None

    def record_critic_ran(self) -> None:
        self.critic_ran = True

    def record_critic_objection(self, reason: str, confidence: float) -> None:
        if self.critic_objection is None:
            self.critic_objection = CriticObjection(
                reason=reason, confidence=confidence)


class RunCancelled(Exception):
    pass


class RunOutcome:
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class Runner:
    def __init__(self, tenant_id, run_id, workspace_id="", *, discipline: SessionDiscipline | None = None):
        self.tenant_id, self.run_id, self.workspace_id = tenant_id, run_id, workspace_id
        self.seq = 0
        self.pause_ctl: PauseController | None = None
        self._pending_approval = None
        self._loop_ctx: dict = {}
        self._tool_results: dict[str, str] = {}
        # session 纪律注入点（批次F wave-6 任务O，见 session_discipline.py）：
        # 缺省为 exclusive()——无锁直通 + 直接 commit，等价于改造前的行为。
        # 未来 workflow agent 节点复用 Runner、传入共享 session 的锁/延迟提交
        # 策略时才会用到非默认值；本波不改变任何默认路径的行为。
        self._discipline = discipline or SessionDiscipline.exclusive()

    async def emit(self, db, type_, payload):
        from app.eventbus.bus import build_run_event, publish_run_event

        self.seq += 1
        if settings.EVENT_BUS == "kafka":
            event = build_run_event(
                run_id=self.run_id, tenant_id=self.tenant_id, seq=self.seq,
                event_type=type_, payload=payload,
                workspace_id=self.workspace_id or None)
            await publish_run_event(event)
            return

        db.add(RunEvent(tenant_id=self.tenant_id, run_id=self.run_id,
                        seq=self.seq, type=type_, payload=payload))
        await db.flush()
        legacy = json.dumps({"seq": self.seq, "type": type_, "payload": payload},
                            ensure_ascii=False)
        await redis_client.publish(
            f"tenant:{self.tenant_id}:run:{self.run_id}:events", legacy)

    async def _load_event_seq(self, db) -> int:
        return await db.scalar(select(func.coalesce(func.max(RunEvent.seq), 0))
                               .where(RunEvent.run_id == self.run_id)) or 0

    async def _check_cancel(self):
        if await redis_client.get(f"cancel:run:{self.run_id}"):
            raise RunCancelled()

    async def execute(self, *, resume: bool = False) -> str:
        outcome = RunOutcome.FAILED
        self.pause_ctl = PauseController(self.tenant_id, self.run_id)
        await self.pause_ctl.start()
        try:
            with tracer.start_as_current_span("agent.run") as span:
                span.set_attribute("tenant.id", self.tenant_id)
                span.set_attribute("run.id", self.run_id)
                async with tenant_session(self.tenant_id) as db:
                    run = await db.get(Run, self.run_id)
                    if not run:
                        return RunOutcome.FAILED
                    self.seq = await self._load_event_seq(db)
                    if run.status not in (RunStatus.queued, RunStatus.running,
                                          RunStatus.paused):
                        return run.status.value

                    if run.status == RunStatus.queued:
                        async with self._discipline.lock():
                            try:
                                await transition(db, self.run_id, "queued", "running",
                                                 reason="resume" if resume else "start",
                                                 commit=False)
                            except StaleTransition:
                                await db.refresh(run)
                                if run.status.value in TERMINAL:
                                    return run.status.value
                                raise
                            run.trace_id = format(span.get_span_context().trace_id, "032x")
                            await self.emit(db, "run.started" if not resume else "run.resumed",
                                            {"run_id": self.run_id})
                            await self._discipline.commit(db)

                    policy = await PolicyService.get(db, self.tenant_id)
                    usage = UsageMeter(self.tenant_id, self.workspace_id, self.run_id)
                    tools = ToolRegistry.for_tenant(policy)
                    agents = await AgentRegistry.load(db, self.tenant_id)

                    if resume:
                        restored = await self._restore_from_checkpoint(db, run, agents, usage)
                        if restored:
                            current, turn, history = restored
                        else:
                            log.warning("resume without checkpoint run=%s, cold start", self.run_id)
                            current = agents.get(
                                run.agent_config.get("agent", agents.default_name))
                            turn, history = 0, await self._build_history(db, run, current)
                    else:
                        state = await StateService.load(db, self.tenant_id, self.run_id)
                        if state and state.history:
                            current = agents.get(state.current_agent)
                            turn, history = state.turn, state.history
                            await self.emit(db, "run.resumed",
                                            {"agent": current.name, "turn": turn})
                        else:
                            current = agents.get(
                                run.agent_config.get("agent", agents.default_name))
                            turn = 0
                            history = await self._build_history(db, run, current)

                    try:
                        loop_outcome = await self._agent_loop(
                            db, run, agents, current, tools, policy, usage, history, turn)
                        if loop_outcome == RunOutcome.PAUSED:
                            outcome = RunOutcome.PAUSED
                        else:
                            await StateService.clear(db, self.tenant_id, self.run_id)
                            outcome = loop_outcome or RunOutcome.COMPLETED
                    except RunCancelled:
                        async with self._discipline.lock():
                            try:
                                await transition(db, self.run_id, run.status.value,
                                                 "cancelled", reason="user cancel", commit=False)
                            except StaleTransition:
                                pass
                            await self.emit(db, "run.cancelled", {})
                            await self._discipline.commit(db)
                        outcome = RunOutcome.CANCELLED
                    except GuardrailBlocked as e:
                        await self._fail(db, run, f"guardrail blocked: {e}", usage)
                        outcome = RunOutcome.FAILED
                    except Exception as e:
                        log.exception("run %s failed", self.run_id)
                        await self._fail(db, run, str(e), usage)
                        outcome = RunOutcome.FAILED
                    finally:
                        if outcome != RunOutcome.PAUSED:
                            await SandboxManager.release_for_run(
                                self.tenant_id, run.session_id, usage)
                            async with self._discipline.lock():
                                await usage.flush(db)
                                run.usage = usage.snapshot()
                                if outcome != RunOutcome.CANCELLED:
                                    refreshed = await db.get(Run, self.run_id)
                                    if refreshed and refreshed.status.value not in TERMINAL:
                                        run.finished_at = datetime.utcnow()
                                await self._discipline.commit(db)
                        else:
                            await SandboxManager.release_for_run(
                                self.tenant_id, run.session_id, usage)
                            async with self._discipline.lock():
                                await usage.flush(db)
                                run.usage = usage.snapshot()
                                await self._discipline.commit(db)
        finally:
            await self.pause_ctl.stop()
        return outcome

    async def _agent_loop(self, db, run, agents, current, tools,
                          policy, usage, history, start_turn=0) -> str:
        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        paused_from = "running"
        self._loop_ctx = {"current": current, "turn": start_turn, "history": history, "usage": usage}
        for turn in range(start_turn, settings.MAX_AGENT_TURNS):
            self._loop_ctx.update({"current": current, "turn": turn, "history": history, "usage": usage})
            await self._check_cancel()
            if reason := await self.pause_ctl.pause_requested():
                await self._do_pause(db, run, current, turn, history,
                                     paused_from=paused_from, reason=reason, usage=usage)
                return RunOutcome.PAUSED

            async with self._discipline.lock():
                await StateService.checkpoint(db, self.tenant_id, self.run_id,
                                              current_agent=current.name, turn=turn,
                                              history=history, seq=self.seq,
                                              usage_partial=usage.snapshot(),
                                              pending_tool_call=self._pending_approval,
                                              tool_results=self._tool_results,
                                              commit=False)
                await self._discipline.commit(db)
            paused_from = "running"

            est_p, est_c = router.estimate_tokens(history)
            est_cost = router.estimate_cost_usd("", current.model, est_p, est_c)
            try:
                await BudgetGuard.reserve(self.tenant_id, self.run_id, est_cost, policy)
            except BudgetExceeded as e:
                await self.emit(db, "run.budget_exceeded",
                                {"scope": e.scope, "used": e.used, "limit": e.limit})
                raise GuardrailBlocked(str(e))

            schemas = tools.schemas(only=current.tool_names) \
                      + agents.virtual_tool_schemas(current)
            with tracer.start_as_current_span("model.inference") as sp:
                sp.set_attribute("agent.name", current.name)

                async def on_delta(text):
                    await self.emit(db, "model.delta",
                                    {"agent": current.name, "text": text})

                async def on_provider(name, est):
                    await self.emit(db, "model.provider",
                                    {"provider": name, "model": current.model,
                                     "est_cost_usd": round(est, 6)})

                if not await BillingService.check_monthly_quota(
                        db, self.tenant_id):
                    raise GuardrailBlocked(
                        "monthly model token quota exceeded")
                result = await router.chat(current.model, history, schemas,
                                           on_delta=on_delta,
                                           on_provider=on_provider,
                                           tenant_id=self.tenant_id,
                                           tenant_token=tenant_token)
            usage.add_tokens(result.usage, model=current.model,
                             provider=result.provider, cost_usd=result.cost_usd)
            await usage.check_token_quota(policy)
            await BudgetGuard.settle(self.tenant_id, self.run_id, est_cost, result.cost_usd)
            await CostTimeseries.record(self.tenant_id, result.cost_usd)

            if not result.tool_calls:
                await self._finish(db, run, result.content, usage)
                if settings.LOOP_ENGINE_EVIDENCE_ENABLED:
                    # 批次F wave-7 任务R：无 tool_calls 的这一轮同样是一次
                    # 完整的决策（模型直接给出最终结论），也要留证据——
                    # collector 是空的（没有工具调用，Critic 也不可能跑，
                    # 因为 Critic 只在 requires_approval 的工具调用前触发）。
                    await self._record_evidence(
                        db, current, schemas, result.content,
                        _TurnEvidenceCollector())
                if settings.LOOP_ENGINE_SHADOW_ENABLED:
                    # 二期引擎接入验证：默认关闭，开启时也在真实完成逻辑
                    # 之后才触发，且自己兜底全部异常（见 shadow_eval.py）
                    # ——不会影响、不会延迟、不会阻断上面这行已经产生的
                    # 真实结果。
                    from app.execution.shadow_eval import shadow_evaluate_run
                    await shadow_evaluate_run(
                        tenant_id=self.tenant_id, run_id=self.run_id,
                        history=list(history), tools=list(schemas),
                        model=current.model, tenant_token=tenant_token)
                return RunOutcome.COMPLETED

            history.append(result.as_message())

            # LOOP_ENGINE_PARALLEL_TOOLS（默认关闭，关闭时下面这段永远不执行，
            # 走的是原有的串行 for-call 路径）：只有当这一轮的全部 tool_calls
            # 都是「无需审批的普通工具调用」（没有缓存命中、没有 handoff、
            # 没有子agent调用——那几种都会改变 current agent 或依赖顺序副
            # 作用，混进并发会打乱历史/审批语义）且全部命中
            # _PARALLEL_SAFE_TOOLS 白名单（已核实这些 handler 只碰沙箱、不碰
            # ctx.db；其余工具可能直接用 ctx.db 读写，AsyncSession 不支持并发
            # 使用，混进去会间歇性 InvalidRequestError 或错乱 flush）时才用
            # asyncio.gather 并发跑。任何一个调用命中 requires_approval，或
            # 有工具不在白名单内，整轮退回串行——并行绕过审批是不可接受的。
            use_parallel = (
                settings.LOOP_ENGINE_PARALLEL_TOOLS
                and len(result.tool_calls) > 1
                and all(
                    not self._history_has_tool_result(history, c.id)
                    and not agents.parse_handoff(c.name)
                    and not agents.parse_agent_tool(c.name)
                    and c.name in _PARALLEL_SAFE_TOOLS
                    for c in result.tool_calls)
                and not any(tools.requires_approval(c.name, policy)
                           for c in result.tool_calls)
            )
            # 批次F wave-7 任务R：只有开关打开时才真的构造 collector 并
            # 把它传进各分支——关闭时全程传 None，_execute_tool 等方法的
            # 证据收集分支整体跳过，本轮不产生任何 evidence 相关的额外
            # 状态或事件。
            turn_evidence = _TurnEvidenceCollector() \
                if settings.LOOP_ENGINE_EVIDENCE_ENABLED else None
            if use_parallel:
                await self._check_cancel()
                # evidence kwarg 只在开关打开时才传——关闭时完全不碰这个
                # 参数（连 None 都不显式传），保证任何替换了
                # ``_execute_tools_parallel``/``_execute_tool`` 的调用方
                # （包括既有测试里的 6 参数 stub）在开关关闭时的调用签名
                # 与接线前逐字节一致。
                if turn_evidence is not None:
                    outputs = await self._execute_tools_parallel(
                        db, run, tools, policy, usage, result.tool_calls,
                        evidence=turn_evidence)
                else:
                    outputs = await self._execute_tools_parallel(
                        db, run, tools, policy, usage, result.tool_calls)
                for call, output in zip(result.tool_calls, outputs):
                    history.append({"role": "tool", "tool_call_id": call.id, "content": output})
            else:
                for call in result.tool_calls:
                    await self._check_cancel()
                    if self._history_has_tool_result(history, call.id):
                        continue
                    target = agents.parse_handoff(call.name)
                    if target:
                        current = agents.get(target)
                        await self.emit(db, "agent.handoff",
                                        {"to": target, "reason": call.args.get("reason", "")})
                        handoff_output = json.dumps({"handoff": target, "ok": True})
                        history.append({"role": "tool", "tool_call_id": call.id,
                                        "content": handoff_output})
                        if turn_evidence is not None:
                            # handoff 不经过工具注册表，也没有审批概念——
                            # approval_required/obtained 如实记 False。
                            turn_evidence.tool_calls.append(ToolCallEvidence(
                                name=call.name, version=_EVIDENCE_TOOL_VERSION,
                                args=dict(call.args),
                                result=_evidence_result_dict(handoff_output),
                                approval_required=False, approval_obtained=False))
                        continue
                    sub = agents.parse_agent_tool(call.name)
                    if sub:
                        output = await self._run_sub_agent(
                            db, agents.get(sub), tools, policy, usage,
                            call.args.get("question", ""))
                        history.append({"role": "tool", "tool_call_id": call.id, "content": output})
                        if turn_evidence is not None:
                            # 子agent 调用同样不走本轮的工具审批流（它自己
                            # 内部的工具调用有自己独立的、这里不追踪的审批/
                            # 执行过程，见 _TurnEvidenceCollector docstring）。
                            turn_evidence.tool_calls.append(ToolCallEvidence(
                                name=call.name, version=_EVIDENCE_TOOL_VERSION,
                                args={"question": call.args.get("question", "")},
                                result=_evidence_result_dict(output),
                                approval_required=False, approval_obtained=False))
                        continue
                    if turn_evidence is not None:
                        output = await self._execute_tool(
                            db, run, tools, policy, usage, call, evidence=turn_evidence)
                    else:
                        output = await self._execute_tool(db, run, tools, policy, usage, call)
                    history.append({"role": "tool", "tool_call_id": call.id, "content": output})

            if settings.LOOP_ENGINE_EVIDENCE_ENABLED:
                await self._record_evidence(
                    db, current, schemas, result.content, turn_evidence)

            # LOOP_ENGINE_TERMINATION_ENABLED（默认关闭，关闭时 termination.evaluate
            # 完全不会被调用，执行路径与现状逐字节等价）：每轮工具调用处理完
            # 之后判定是否提前终止。本阶段只有 cost_usd_spent 是真实信号
            # （来自 UsageMeter 累计花费）；置信度/边际收益没有可靠信号来源，
            # confidence 传 0.0、confidence_threshold 显式传 float("inf")——
            # 不依赖「0.0 恰好小于默认阈值 0.85」这种巧合，而是明确声明「本
            # 阶段禁用 confidence_reached 判据」。成本硬顶同理：不吃
            # TerminationPolicy.max_cost_usd 的默认值 2.0（那是每个 run 强制
            # 加 $2 硬顶的产品决策，不该靠纯函数默认参数静默生效），只有
            # LOOP_ENGINE_MAX_COST_USD 显式配置成 >0 才会真正让
            # cost_exceeded 生效，否则同样传 float("inf") 视为「本阶段不设
            # 成本终止」。marginal_gain_history 传空 tuple，
            # marginal_gain_decay 因此在真实生产流量里目前也不会被触发——
            # 三个判据里阶段一只有 cost_exceeded 在配置后才会真正生效（下一
            # 阶段接入 Context Assembly / Critic 后再喂真实置信度信号）。
            if settings.LOOP_ENGINE_TERMINATION_ENABLED:
                max_cost = (settings.LOOP_ENGINE_MAX_COST_USD
                           if settings.LOOP_ENGINE_MAX_COST_USD > 0 else float("inf"))
                decision = loop_termination.evaluate(
                    loop_termination.TerminationState(
                        turn=turn,
                        confidence=0.0,
                        cost_usd_spent=usage.cost_usd,
                    ),
                    loop_termination.TerminationPolicy(
                        max_turns=settings.MAX_AGENT_TURNS,
                        confidence_threshold=float("inf"),
                        max_cost_usd=max_cost,
                    ),
                )
                if decision.should_stop:
                    await self.emit(db, "loop.terminated",
                                    {"reason": decision.reason, "turn": turn,
                                     "cost_usd": usage.cost_usd})
                    await self._finish(db, run, result.content, usage)
                    return RunOutcome.COMPLETED

        await self._fail(db, run, "max agent turns exceeded", usage)
        return RunOutcome.FAILED

    async def _record_evidence(self, db, current, schemas, reasoning,
                               collector: "_TurnEvidenceCollector") -> None:
        """批次F wave-7 任务R：把本轮已经收集好的证据组装成
        ``EvidenceRecord`` 并落一条 ``RunEvent``（event="evidence.recorded"，
        payload=``EvidenceRecord.to_dict()``）。只在
        ``settings.LOOP_ENGINE_EVIDENCE_ENABLED`` 打开时被调用（调用点见
        ``_agent_loop``），走现有 ``self.emit`` 机制，因此自动遵守
        ``self._discipline`` 的 session 纪律——``emit`` 内部直接 ``db.add``
        + ``flush``，不涉及本方法自己去拿锁/commit。

        Snapshot 里拿不到的字段诚实处理（不编造数据），理由集中写在
        ``Snapshot`` 构造那几行旁边，不重复展开：

        - ``signals={}``：Runner 这一层不持有任何经济信号，那是 domain 侧
          的东西。
        - ``memory_hits=()``：记忆检索是会话级别一次性做的（见
          ``_build_history``），拿不到"这一轮特定命中了哪些 memory"这个
          粒度，宁可留空也不把会话级结果套成本轮命中。
        - ``objective_id``：记 ``_EVIDENCE_NO_OBJECTIVE`` 哨兵值——Runner
          没有 engine 侧 playbook/objective 体系里那种领域目标 id。
        - ``playbook_id``/``playbook_version``：Runner 用 agent 配置驱动
          循环，没有真正的 playbook 版本控制；用 ``agent:<name>`` 作为
          最接近的替代物，版本固定记 1，不假装有版本追踪能力。
        - ``available_tools``/``clock``：真实数据（本轮实际喂给模型的工具
          schema 名称列表 / 本轮时间戳）。

        ``env`` 恒为 ``"prod"``：Runner 是生产 agent 执行路径本身，不存在
        切到 sim 的分支——sim/prod 隔离是 RSI self-improve 评测（另见
        ``engine/rsi/pacing.py``）的概念，那条路径根本不经过这个 Runner。
        """
        available_tools = tuple(
            (s.get("function") or {}).get("name", "") for s in schemas)
        now_iso = datetime.utcnow().isoformat() + "Z"
        snapshot = Snapshot(
            signals={},
            memory_hits=(),
            objective_id=_EVIDENCE_NO_OBJECTIVE,
            available_tools=available_tools,
            playbook_id=f"agent:{current.name}",
            playbook_version=1,
            clock=now_iso,
        )
        record = EvidenceRecord(
            snapshot=snapshot,
            reasoning=reasoning or "",
            tool_calls=tuple(collector.tool_calls),
            critic=collector.critic_objection,
            critic_ran=collector.critic_ran,
            env="prod",
            run_id=self.run_id,
            playbook_id=f"agent:{current.name}",
            playbook_version=1,
            created_at=now_iso,
        )
        await self.emit(db, "evidence.recorded", record.to_dict())

    async def _do_pause(self, db, run, current, turn, history, *, paused_from, reason, usage):
        cp = Checkpoint(run_id=self.run_id, tenant_id=self.tenant_id, data={
            "messages": history, "history": history,
            "current_agent": current.name, "iteration": turn, "turn": turn,
            "seq": self.seq, "usage_partial": usage.snapshot(),
            "pending_approval": self._pending_approval, "paused_from": paused_from,
            "tool_results": self._tool_results,
        }, version=0)
        async with self._discipline.lock():
            existing = await load_checkpoint(db, self.run_id)
            if existing:
                cp.version = existing.version
            await save_checkpoint(db, cp, commit=False)
            try:
                await transition(db, self.run_id, paused_from, "paused", reason=reason, commit=False)
            except StaleTransition:
                refreshed = await db.get(Run, self.run_id)
                if refreshed and refreshed.status.value in TERMINAL:
                    return
                raise
            await self.emit(db, "run.paused", {"reason": reason, "paused_from": paused_from,
                                               "iteration": turn})
            await self._discipline.commit(db)
        log.info("run %s paused at iteration %d (%s)", self.run_id, turn, reason)

    async def _restore_from_checkpoint(self, db, run, agents, usage):
        cp = await load_checkpoint(db, self.run_id)
        if cp is None:
            return None
        d = cp.data
        history = d.get("messages") or d.get("history") or []
        turn = d.get("iteration", d.get("turn", 0))
        self.seq = d.get("seq", 0)
        agent_name = d.get("current_agent", agents.default_name)
        current = agents.get(agent_name)
        partial = d.get("usage_partial") or {}
        if partial:
            usage.restore(partial)
        self._pending_approval = d.get("pending_approval")
        self._tool_results = dict(d.get("tool_results") or {})
        await self.emit(db, "run.resumed", {"iteration": turn})
        return current, turn, history

    @staticmethod
    def _history_has_tool_result(history: list, tool_call_id: str) -> bool:
        for msg in history:
            if msg.get("role") == "tool" and msg.get("tool_call_id") == tool_call_id:
                return True
        return False

    async def _execute_tool(self, db, run, tools, policy, usage, call, *,
                            evidence: "_TurnEvidenceCollector | None" = None) -> str:
        """``evidence``（默认 ``None``）：批次F wave-7 任务R 接线点——不为
        None 时把这次调用的完整证据（含审批状态）追加进去。``None`` 时
        （比如 ``_run_sub_agent`` 调用本方法处理子agent 自己的工具调用）
        整段证据收集逻辑跳过，不做任何多余工作，行为与接线前完全一致。
        """
        if call.id in self._tool_results:
            output = self._tool_results[call.id]
            await self.emit(db, "tool.result", {
                "id": call.id, "name": call.name, "output": output[:4000], "cached": True,
            })
            if evidence is not None:
                # 命中缓存＝这次调用此前已经真实执行完成过；若它当时需要
                # 审批，能走到"执行完成并缓存结果"这一步就说明当时已经
                # 获批——不可能是"未批先执行"，否则不会有缓存结果。
                cached_needs_approval = tools.requires_approval(call.name, policy)
                evidence.tool_calls.append(ToolCallEvidence(
                    name=call.name, version=_EVIDENCE_TOOL_VERSION,
                    args=dict(call.args), result=_evidence_result_dict(output),
                    approval_required=cached_needs_approval,
                    approval_obtained=cached_needs_approval))
            return output
        await self.emit(db, "tool.call", {"id": call.id, "name": call.name, "args": call.args})
        try:
            await Guardrails.check_tool_call(policy, call)
            PolicyService.check_tool_allowed(policy, call.name)
        except GuardrailBlocked as e:
            await self.emit(db, "tool.blocked", {"name": call.name, "reason": str(e)})
            blocked_output = json.dumps({"error": f"blocked by guardrail: {e}"})
            if evidence is not None:
                # Guardrail 拦截发生在审批判定之前——这次调用压根没走到
                # "是否需要审批"这一步，approval_required 记 False 如实
                # 反映"审批机制根本没被触发"，而不是伪造一个 True/False。
                evidence.tool_calls.append(ToolCallEvidence(
                    name=call.name, version=_EVIDENCE_TOOL_VERSION,
                    args=dict(call.args), result=_evidence_result_dict(blocked_output),
                    approval_required=False, approval_obtained=False))
            return blocked_output
        needs_approval = tools.requires_approval(call.name, policy)
        if needs_approval and settings.LOOP_ENGINE_CRITIC_ENABLED:
            blocked, reason = await self._run_critic(db, call, evidence)
            if blocked:
                if evidence is not None:
                    # Critic 拦下＝没有真正执行——同 evidence.py 构造期的
                    # 不变量，未批（这里等价于"被 Critic 否决，根本没进入
                    # 审批流"）就不该有 result。
                    evidence.tool_calls.append(ToolCallEvidence(
                        name=call.name, version=_EVIDENCE_TOOL_VERSION,
                        args=dict(call.args), result=None,
                        approval_required=True, approval_obtained=False))
                return json.dumps({"error": f"blocked by critic: {reason}"})
        if needs_approval:
            approved = await self._request_approval(db, run, call)
            if approved is None:
                if evidence is not None:
                    evidence.tool_calls.append(ToolCallEvidence(
                        name=call.name, version=_EVIDENCE_TOOL_VERSION,
                        args=dict(call.args), result=None,
                        approval_required=True, approval_obtained=False))
                return json.dumps({"error": "paused during approval"})
            if not approved:
                if evidence is not None:
                    evidence.tool_calls.append(ToolCallEvidence(
                        name=call.name, version=_EVIDENCE_TOOL_VERSION,
                        args=dict(call.args), result=None,
                        approval_required=True, approval_obtained=False))
                return json.dumps({"error": "rejected or expired by approver"})
        ctx = ToolContext(tenant_id=self.tenant_id, run_id=self.run_id,
                          session_id=run.session_id, db=db, emit=self.emit, usage=usage,
                          workspace_id=self.workspace_id, user_id=run.user_id)
        with tracer.start_as_current_span(f"tool.{call.name}"):
            output = await tools.execute(ctx, call)
        self._tool_results[call.id] = output
        usage.add_tool_call(call.name)
        await self.emit(db, "tool.result", {"id": call.id, "name": call.name,
                                            "output": output[:4000]})
        if evidence is not None:
            evidence.tool_calls.append(ToolCallEvidence(
                name=call.name, version=_EVIDENCE_TOOL_VERSION,
                args=dict(call.args), result=_evidence_result_dict(output),
                approval_required=needs_approval, approval_obtained=needs_approval))
        return output

    async def _run_critic(self, db, call,
                          evidence: "_TurnEvidenceCollector | None" = None) -> tuple[bool, str]:
        """批次F Critic 节点接线（docs/phase2/plan.md §2.1）：高风险动作
        执行前强制自我批判。只在 ``_execute_tool`` 判定 ``requires_approval``
        为 True、且 ``LOOP_ENGINE_CRITIC_ENABLED`` 开启时被调用。返回
        ``(是否拦下, 拦下理由)``。

        模型调用/响应解析由 ``app.engine.loop.critic`` 提供的纯函数负责
        判定（prompt 构造、JSON 解析），引擎本身不直连 LLM——这里只是把
        ``ModelRouter`` 接成一个 ``CriticCaller``。任何异常（模型不可用、
        超时、限流……）一律降级为放行：Critic 是否否决只应该拖慢/挡住
        高风险动作，绝不能因为 Critic 自己故障就拖垮整个 run（同 erp_ai
        的降级哲学），但必须显式 emit "critic.unavailable"，不能悄悄冒充
        「Critic 说 OK」。
        """
        if evidence is not None:
            # 批次F wave-7 任务R：Critic 真的被调用了（不论最终判定是否
            # 可用/放行/拦下），这轮的 critic_ran 就该记 True——"跑没跑"
            # 与"说了什么"是两件独立的事，见 _TurnEvidenceCollector 的
            # docstring。
            evidence.record_critic_ran()
        current = self._loop_ctx.get("current")
        model = getattr(current, "model", "") or ""
        prompt = loop_critic.CriticPrompt(
            action_name=call.name, args=dict(call.args), risk_level="high")
        verdict = loop_critic.CriticVerdict.unavailable()
        if model:
            try:
                router = ModelRouter.get()
                tenant_token = await BillingService.get_tenant_newapi_token(
                    db, self.tenant_id)
                result = await router.chat(
                    model, list(prompt.to_messages()), (),
                    tenant_id=self.tenant_id, tenant_token=tenant_token)
                verdict = loop_critic.parse_verdict(result.content)
            except Exception as e:
                log.warning("critic unavailable for run=%s call=%s: %s",
                           self.run_id, call.name, e)
                verdict = loop_critic.CriticVerdict.unavailable()

        if not verdict.available:
            await self.emit(db, "critic.unavailable", {"name": call.name})
            return False, ""
        if loop_critic.should_block(
                verdict, min_confidence=settings.LOOP_ENGINE_CRITIC_MIN_CONFIDENCE):
            objection = verdict.objection
            await self.emit(db, "critic.blocked", {
                "name": call.name, "reason": objection.reason,
                "confidence": objection.confidence})
            if evidence is not None:
                evidence.record_critic_objection(objection.reason, objection.confidence)
            return True, objection.reason
        await self.emit(db, "critic.passed", {"name": call.name, "critic_ran": True})
        return False, ""

    async def _execute_tools_parallel(self, db, run, tools, policy, usage, calls, *,
                                      evidence: "_TurnEvidenceCollector | None" = None) -> list[str]:
        """并行分支专用：与 ``_execute_tool`` 逐条路径行为对应，但拆成三段，
        确保同一个 AsyncSession（``db``）的所有使用都留在串行段——
        SQLAlchemy AsyncSession 不支持并发使用，混进 gather 会间歇性抛
        InvalidRequestError 或让 flush 错乱。只有已知不碰 ctx.db 的白名单
        工具（见 ``_PARALLEL_SAFE_TOOLS``）的 ``tools.execute`` 本体会被并发。

        三段：
        1. 串行逐个 emit ``tool.call``＋Guardrails/Policy 检查——命中
           ``self._tool_results`` 缓存或被 guardrail 拦截的直接在这一段
           定案（各自的 emit 已经发出），不进第二段。
        2. 并发跑第一段判定为「需要真正执行」的那些 ``tools.execute``（不
           碰 db，只碰沙箱）。
        3. 串行按调用顺序逐个补发 ``tool.result``＋``usage.add_tool_call``、
           写回 ``self._tool_results`` 缓存。

        调用方（``_agent_loop``）已经保证这批 calls 里没有一个
        ``requires_approval``，所以这里不重复走 ``_request_approval`` 那条
        长轮询审批路径。

        ``evidence``（默认 ``None``，同 ``_execute_tool`` 的接线点）：不为
        None 时给这批 calls 逐条追加证据。因为调用方已经保证批内没有
        ``requires_approval`` 的调用，approval_required/obtained 在这条分支
        里恒为 False——不是遗漏，是这条路径本身的不变量。
        """
        pending: dict[str, dict] = {}
        for call in calls:
            if call.id in self._tool_results:
                output = self._tool_results[call.id]
                await self.emit(db, "tool.result", {
                    "id": call.id, "name": call.name, "output": output[:4000], "cached": True,
                })
                pending[call.id] = {"outcome": "done", "output": output}
                continue
            await self.emit(db, "tool.call",
                            {"id": call.id, "name": call.name, "args": call.args})
            try:
                await Guardrails.check_tool_call(policy, call)
                PolicyService.check_tool_allowed(policy, call.name)
            except GuardrailBlocked as e:
                await self.emit(db, "tool.blocked", {"name": call.name, "reason": str(e)})
                pending[call.id] = {"outcome": "done",
                                    "output": json.dumps({"error": f"blocked by guardrail: {e}"})}
                continue
            pending[call.id] = {"outcome": "run", "output": None}

        to_run = [c for c in calls if pending[c.id]["outcome"] == "run"]
        if to_run:
            ctx = ToolContext(tenant_id=self.tenant_id, run_id=self.run_id,
                              session_id=run.session_id, db=db, emit=self.emit, usage=usage,
                              workspace_id=self.workspace_id, user_id=run.user_id)

            async def _run_one(call):
                with tracer.start_as_current_span(f"tool.{call.name}"):
                    return await tools.execute(ctx, call)

            outputs = await asyncio.gather(*(_run_one(c) for c in to_run))
            for call, output in zip(to_run, outputs):
                pending[call.id]["output"] = output

        results = []
        for call in calls:
            entry = pending[call.id]
            output = entry["output"]
            if entry["outcome"] == "run":
                self._tool_results[call.id] = output
                usage.add_tool_call(call.name)
                await self.emit(db, "tool.result", {"id": call.id, "name": call.name,
                                                    "output": output[:4000]})
            if evidence is not None:
                evidence.tool_calls.append(ToolCallEvidence(
                    name=call.name, version=_EVIDENCE_TOOL_VERSION,
                    args=dict(call.args), result=_evidence_result_dict(output),
                    approval_required=False, approval_obtained=False))
            results.append(output)
        return results

    async def _request_approval(self, db, run, call):
        import asyncio
        import time

        async with self._discipline.lock():
            approval = ApprovalRequest(
                tenant_id=self.tenant_id, run_id=self.run_id,
                tool_call_id=call.id, tool_name=call.name, tool_args=call.args,
                requested_by=run.user_id)
            db.add(approval)
            await db.flush()
            self._pending_approval = {"approval_id": approval.id,
                                      "tool_call": {"id": call.id, "name": call.name,
                                                    "args": call.args}}
            try:
                await transition(db, self.run_id, "running", "awaiting_approval",
                                 reason="approval", commit=False)
            except StaleTransition:
                pass
            await self.emit(db, "approval.required",
                            {"approval_id": approval.id, "tool": call.name, "args": call.args})
            await self._discipline.commit(db)

        # 注意：下面这段长轮询（最长 1 小时，每 5 秒 poll 一次 redis/db）
        # 故意不放进 lock() 里——它大部分时间在 asyncio.sleep，如果持锁
        # sleep 会长时间占住共享 session，饿死其他协程。db.get() 是只读，
        # 不需要互斥保护；真正的写操作（下面的 transition+emit+commit）
        # 会在拿到结果后单独再进一次 lock()。
        key = ApprovalService._key(self.tenant_id, self.run_id, call.id)
        deadline = time.monotonic() + 3600
        approved = False
        decided = False
        while time.monotonic() < deadline:
            if reason := await self.pause_ctl.pause_requested():
                ctx = self._loop_ctx
                await self._do_pause(
                    db, run, ctx.get("current"), ctx.get("turn", 0), ctx.get("history", []),
                    paused_from="awaiting_approval", reason=reason,
                    usage=ctx.get("usage"))
                return None
            val = await redis_client.get(key)
            if val:
                approved = json.loads(val)["approved"]
                decided = True
                break
            pending = await db.get(ApprovalRequest, approval.id)
            if pending and pending.status != ApprovalStatus.pending:
                approved = pending.status == ApprovalStatus.approved
                decided = True
                break
            await asyncio.sleep(5)

        if not decided:
            approved = False

        async with self._discipline.lock():
            try:
                await transition(db, self.run_id, "awaiting_approval", "running",
                                 reason="approval decided", commit=False)
            except StaleTransition:
                pass
            self._pending_approval = None
            await self.emit(db, "approval.decided",
                            {"approval_id": approval.id, "approved": approved})
            await self._discipline.commit(db)
        return approved

    async def _run_sub_agent(self, db, agent, tools, policy, usage, question, max_turns=8) -> str:
        await self.emit(db, "agent.tool.start", {"agent": agent.name, "question": question})
        sub_history = [{"role": "system", "content": agent.instructions},
                       {"role": "user", "content": question}]
        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        for _ in range(max_turns):
            if not await BillingService.check_monthly_quota(
                    db, self.tenant_id):
                raise GuardrailBlocked(
                    "monthly model token quota exceeded")
            result = await router.chat(agent.model, sub_history,
                                       tools.schemas(only=agent.tool_names),
                                       tenant_id=self.tenant_id,
                                       tenant_token=tenant_token)
            usage.add_tokens(result.usage, model=agent.model,
                             provider=result.provider, cost_usd=result.cost_usd)
            if not result.tool_calls:
                await self.emit(db, "agent.tool.end",
                                {"agent": agent.name, "answer": result.content[:1000]})
                return result.content
            sub_history.append(result.as_message())
            for call in result.tool_calls:
                run = await db.get(Run, self.run_id)
                output = await self._execute_tool(db, run, tools, policy, usage, call)
                sub_history.append({"role": "tool", "tool_call_id": call.id, "content": output})
        return json.dumps({"error": "sub-agent max turns exceeded"})

    async def _finish(self, db, run, content, usage):
        async with self._discipline.lock():
            msg = Message(tenant_id=self.tenant_id, session_id=run.session_id,
                          run_id=self.run_id, role="assistant",
                          content={"text": content})
            db.add(msg)
            await db.flush()
            rows = (await db.execute(select(Message)
                .where(Message.session_id == run.session_id)
                .order_by(Message.created_at))).scalars().all()
            await MemoryService.update_session_summary(
                db,
                tenant_id=self.tenant_id,
                workspace_id=self.workspace_id,
                session_id=run.session_id,
                messages=[
                    {"id": m.id, "role": m.role, "content": m.content}
                    for m in rows if m.role in ("user", "assistant")
                ],
            )
            await MemoryService.capture_candidates(
                db,
                tenant_id=self.tenant_id,
                workspace_id=self.workspace_id,
                session_id=run.session_id,
                run_id=self.run_id,
                user_id=run.user_id,
                messages=[
                    {"id": m.id, "role": m.role, "content": m.content}
                    for m in rows[-6:]
                ],
            )
            try:
                await transition(db, self.run_id, run.status.value, "completed",
                                 reason="done", commit=False)
            except StaleTransition:
                run.status = RunStatus.completed
            await self.emit(db, "run.completed",
                            {"content": content, "usage": usage.snapshot()})
            await self._discipline.commit(db)

    async def _fail(self, db, run, reason, usage):
        async with self._discipline.lock():
            try:
                await transition(db, self.run_id, run.status.value, "failed",
                                 reason=reason[:200], extra={"error": reason[:2000]},
                                 commit=False)
            except StaleTransition:
                run.status, run.error = RunStatus.failed, reason[:2000]
            await self.emit(db, "run.failed", {"reason": reason, "usage": usage.snapshot()})
            await self._discipline.commit(db)

    async def _build_history(self, db, run, agent) -> list:
        skills = (await db.execute(select(Skill).where(
            Skill.tenant_id == self.tenant_id, Skill.enabled == True))).scalars().all()
        system = DEFAULT_SYSTEM_PROMPT + "\n" + agent.instructions
        if run.agent_config.get("system_prompt"):
            system += "\n" + run.agent_config["system_prompt"]
        summary = await MemoryService.get_session_summary(
            db, tenant_id=self.tenant_id, session_id=run.session_id)
        for s in skills:
            system += f"\n\n## Skill: {s.name}\n{s.instructions}"
        rows = (await db.execute(select(Message)
            .where(Message.session_id == run.session_id)
            .order_by(Message.created_at.desc()).limit(40))).scalars().all()
        msgs = [{"role": m.role, "content": m.content.get("text", "")}
                for m in reversed(rows) if m.role in ("user", "assistant")]
        query = "\n".join(m["content"] for m in msgs[-4:])
        memories = await MemoryService.search(
            db,
            tenant_id=self.tenant_id,
            workspace_id=self.workspace_id,
            session_id=run.session_id,
            run_id=self.run_id,
            user_id=run.user_id,
            query=query,
            limit=8,
        )
        memory_block = MemoryService.format_for_prompt(memories, summary)
        if memory_block:
            system += "\n\n" + memory_block
        return [{"role": "system", "content": system}] + msgs
