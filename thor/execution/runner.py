import asyncio
import copy
import json
import logging
import time
from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, select

from thor_platform.config import settings
from thor.engine.contracts import Snapshot
from thor.engine.harness.context import (AssembledContext, ContextBudget,
                                        ContextMaterial, DefaultContextStrategy,
                                        MemoryItem as ContextMemoryItem,
                                        ContextStrategy)
from thor.engine.harness.evidence import (CriticObjection, EvidenceRecord,
                                         ToolCallEvidence)
from thor.engine.loop import critic as loop_critic
from thor.engine.loop import react as loop_react
from thor.engine.loop import termination as loop_termination
from thor.engine.loop.debate import DebateStrategy
from thor.engine.loop.plan_execute import PlanExecuteStrategy
from thor.engine.loop.reflexion import ReflexionStrategy
from thor.engine.loop.strategy import LoopParadigm
from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (ApprovalRequest, ApprovalStatus,
                               ExecutionInvocation, Message, Run, RunEvent,
                               RunExecutionMode, RunStatus, Session, Skill)
from thor.execution.pause import PauseController
from thor.execution.delegation import AgentDelegationService
from thor.execution.invocations import (
    InvocationIdentityError,
    invocation_depth,
)
from thor.execution.run_statemachine import (StaleTransition, TERMINAL,
                                            transition)
from thor.execution.session_discipline import SessionDiscipline
from thor.execution.run_context import (EffectSignal, EffectSignalLedger,
                                       RunExecutionContext, RunIdentity)
from thor.engine.failure.contracts import VersionQuadruple
from thor.execution.tool_registry_bridge import resolve_tool_registry
from thor.execution.waits import ExecutionWaitService
from thor_platform.db import tenant_session
from thor_platform.redis_client import redis_client
from thor_platform.observability.tracing import tracer
from thor.platform_services.cost_timeseries import CostTimeseries
from thor.platform_services.policy import PolicyService
from thor.platform_services.usage import UsageMeter
from thor.platform_services.billing import BillingService
from thor.runtime.agents import AgentRegistry
from thor.llm_runtime.approval import ApprovalService
from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
from thor.llm_runtime.guardrails import GuardrailBlocked, Guardrails
from thor.llm_runtime.model_provider import ToolCall
from thor.llm_runtime.model_router import ModelRouter
from thor.llm_runtime.sandbox import SandboxManager
from thor.runtime.state import (Checkpoint, StaleCheckpoint, StateService,
                                load_checkpoint,
                                normalize_completed_tool_batch_receipt,
                                normalize_pending_tool_batch, save_checkpoint)
from thor.runtime.tools import ToolContext
from thor.memory.service import MemoryService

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
from thor.execution.agent_loop_common import PARALLEL_SAFE_TOOLS as _PARALLEL_SAFE_TOOLS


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


# ============================================================================
# 三期 3A5-1a：retrieval.* 信号补齐（docs/phase3/batch3A-plan.md §7）。
# memory_search 是 agent.runtime.tools.ToolRegistry 里注册的普通 tool.call，
# 检索结果混在 tool.result.output 里没有专门的事件承载——fact_retrievals
# 这类下游事实表没有上游信号。两个名字都认：legacy 注册表登记的是
# "memory_search"，统一注册表（app/packs/platform/tools.py）声明的新名是
# "platform.memory.search"；3C6-1 核实生产 Runner 实际切换到哪张注册表之
# 前，两个都收（同 trajectory_archive.py 的 _MEMORY_SEARCH_TOOL_NAMES 一致
# 的理由，不是巧合重复）。
# ============================================================================
_RETRIEVAL_TOOL_NAMES = frozenset({"memory_search", "platform.memory.search"})


def _parse_retrieval_result(output: str) -> dict | None:
    """从 memory_search 的工具输出里解析出「召回条目数/ids/分数」。

    真实数据源：``agent/runtime/tools.py::memory_search`` 返回
    ``[{"id": ..., "scope": ..., "kind": ..., "title": ..., "content": ...,
    "confidence": ...}, ...]``，``ToolRegistry.execute()`` 把它
    ``json.dumps`` 成字符串——所以这里要 ``json.loads`` 解回来。

    "分数"字段的诚实标注：memory_search 的返回形状里唯一贴近"相关性分数"
    的字段是 ``confidence``（写入记忆时人为/agent 给的置信度），不是
    ``agent/memory/service.py::_score()`` 内部用来排序的词法匹配分数——
    那个分数在排序后即被丢弃，从未随结果返回给调用方，工具输出里根本拿
    不到。用 ``confidence`` 是"这个字段确实存在于真实返回值里"的诚实选择，
    不是假装它是检索相关性分数。

    解析失败或形状不对（不是列表——例如工具被拦截时输出的
    ``{"error": ...}``）时返回 ``None``，调用方据此跳过 emit，不产生
    一条"假装有检索结果"的事件。
    """
    try:
        items = json.loads(output)
    except (TypeError, ValueError):
        return None
    if not isinstance(items, list):
        return None
    memory_ids = [str(item["id"]) for item in items
                  if isinstance(item, dict) and item.get("id")]
    scores = [item.get("confidence") for item in items
              if isinstance(item, dict)]
    return {"count": len(items), "memory_ids": memory_ids, "scores": scores}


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


# ============================================================================
# 二期收口第一波（F-24/F-25）：agent 循环里被 Runner._agent_loop 与
# workflow.py::WorkflowEngine._run_agent_unified 各自实现过一份、逻辑本该
# 完全一致的两处判定，收成这里的两个纯函数——不做任何 db/网络/self 状态
# 访问，是"第三套循环"教训（见 agent_loop_common.py 顶部说明）在决策层面
# 的收口：判据只应该有一份，不该有两条路径各抄一遍、谁改了谁忘改另一边。
#
# 两条路径都从这里调用（Runner._agent_loop 就地替换原有内联表达式，行为
# 逐字节不变，见调用处注释；WorkflowEngine 经 Runner.run_agent_turns 间接
# 调用），因此"Runner 驱动 workflow agent 节点"这句话在这两个判定点上是
# 字面成立的——不是文档层面的类比，是同一段被执行的代码。
# ============================================================================

def _parallel_eligible(calls, *, enabled: bool, whitelist: frozenset,
                       requires_approval, exclude=None) -> bool:
    """判定这一轮 tool_calls 是否满足并行执行的全部前提条件：
    开关打开、调用数 > 1、（可选）没有一个命中调用方追加的排除判据、全部
    命中白名单、没有一个需要审批。``exclude``（默认 None=恒不排除）供
    Runner._agent_loop 传入"已在历史里缓存过 / 是 handoff / 是子agent
    调用"这三条 ReAct 循环特有的排除判据——workflow 统一路径没有这些概
    念，传默认值即可，语义上与原 workflow.py 内联判定逐字节一致。"""
    if not enabled or len(calls) <= 1:
        return False
    if exclude is not None and any(exclude(c) for c in calls):
        return False
    if not all(c.name in whitelist for c in calls):
        return False
    if any(requires_approval(c.name) for c in calls):
        return False
    return True


def _evaluate_termination(*, turn: int, cost_usd_spent: float, max_turns: int,
                          max_cost_usd_setting: float):
    """``loop_termination.evaluate`` 的统一参数构造：``max_cost_usd_setting``
    未显式配置（<=0）时视为"本阶段不设成本终止"（``float("inf")``），不
    偷偷吃 ``TerminationPolicy`` 的默认值 2.0（那是走私的产品决策）；
    ``confidence`` 判据同样禁用（阶段一没有真实置信度信号来源，见调用
    处）。两条路径必须共享同一份构造——同名开关不能有两种含义。"""
    max_cost = max_cost_usd_setting if max_cost_usd_setting > 0 else float("inf")
    return loop_termination.evaluate(
        loop_termination.TerminationState(
            turn=turn, confidence=0.0, cost_usd_spent=cost_usd_spent),
        loop_termination.TerminationPolicy(
            max_turns=max_turns, confidence_threshold=float("inf"),
            max_cost_usd=max_cost))


# LoopParadigm 选路（批次F 收口任务二）：只有 PLAN_EXECUTE/REFLEXION/DEBATE
# 三种非默认范式需要查表实例化——REACT 是默认现行为，走 _agent_loop 原有
# 硬编码循环，不经过这张表（见 Runner._resolve_paradigm 的调用处）。
_PARADIGM_STRATEGIES = {
    LoopParadigm.PLAN_EXECUTE: PlanExecuteStrategy,
    LoopParadigm.REFLEXION: ReflexionStrategy,
    LoopParadigm.DEBATE: DebateStrategy,
}


class RunCancelled(Exception):
    pass


class RunOutcome:
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    WAITING = "waiting"
    STALE = "stale"


class Runner:
    def __init__(self, tenant_id, run_id, workspace_id="", *,
                 application_id: str = "",
                 discipline: SessionDiscipline | None = None,
                 context_strategy: ContextStrategy | None = None,
                 context_budget_tokens: int | None = None,
                 versions: VersionQuadruple | None = None,
                 effect_signals: EffectSignalLedger | None = None):
        self.tenant_id, self.run_id, self.workspace_id = tenant_id, run_id, workspace_id
        self.application_id = application_id
        self.seq = 0
        self.pause_ctl: PauseController | None = None
        self._pending_approval = None
        self._pending_tool_batch = None
        self._completed_tool_batch_receipt = None
        self._checkpoint_version = 0
        self._loop_ctx: dict = {}
        self._tool_results: dict[str, str] = {}
        self._pending_events: list[dict] = []
        # session 纪律注入点（批次F wave-6 任务O，见 session_discipline.py）：
        # 缺省为 exclusive()——无锁直通 + 直接 commit，等价于改造前的行为。
        # 未来 workflow agent 节点复用 Runner、传入共享 session 的锁/延迟提交
        # 策略时才会用到非默认值；本波不改变任何默认路径的行为。
        self._discipline = discipline or SessionDiscipline.exclusive()
        # 3C5-1：ContextStrategy 是 runner 的正式依赖注入点。默认策略保持
        # 原来的优先级/裁剪语义；策略变体只能通过同一值对象入口接入，不能
        # 在 runner 内再复制一套拼接逻辑。
        self._context_strategy = context_strategy or DefaultContextStrategy()
        configured_budget = getattr(settings, "CONTEXT_MAX_TOKENS", 0)
        if context_budget_tokens is not None:
            self._context_budget_tokens = int(context_budget_tokens)
        elif configured_budget:
            self._context_budget_tokens = int(configured_budget)
        else:
            # MemoryService historically returned up to eight rows without a
            # token crop.  Keep that byte/semantic contract for the default
            # strategy; ContextOptimizer can supply a bounded budget explicitly.
            self._context_budget_tokens = 1_000_000
        self.run_context = RunExecutionContext(
            identity=RunIdentity(tenant_id=tenant_id, run_id=run_id,
                                 workspace_id=workspace_id),
            versions=versions or VersionQuadruple(),
            effect_signals=effect_signals or EffectSignalLedger(),
        )

    def _event_context(self) -> dict:
        """Stable version/effect envelope shared by runner events."""
        return self.run_context.event_context()

    async def emit(self, db, type_, payload):
        """``env="prod"``（三期 3A5-1a）：Runner 是生产 agent 执行路径本身，
        不存在切到 sim 的分支——sim/prod 隔离是 RSI self-improve 评测
        （engine/rsi/**）的概念，那条路径根本不经过这个 Runner（同
        ``_record_evidence`` 已经做过的同一判定，这里只是把它也接到事件
        总线上）。显式传参而不是依赖 ``build_run_event`` 「未传参兜底成
        prod」的隐式默认值——3A0-3 冻结记录明确把
        `EVENT_SCHEMA_V3_ENABLED` 在生产开启的前置条件定为「env 有真实
        调用点」，见 docs/phase3/batch3A-plan.md §2.3 部署约束一节。

        没有把 tokens_in/tokens_out/cost_usd/latency_ms 也做成本方法的
        显式参数往 v3 顶层列转发（尽管 ``build_run_event`` 已经支持）：
        这个方法签名被全仓测试套件大量 monkeypatch 成
        ``capture_emit(db, type_, payload)`` 这个固定 3 参数形状（见
        ``tests/test_runner_loop_engine.py`` 等）来断言"发生过哪些事
        件"，调用点一旦传关键字参数，换上 stub 的测试会在真实调用处直接
        ``TypeError``。model.call 的 tokens_in/out/cost_usd/latency_ms
        因此只落在 ``payload`` 字典里（trajectory_archive.py 的
        model.call step 分支也是从 payload 取值，不依赖顶层列）——v3
        顶层列这几个字段对 model.call 事件保持默认值，是本次任务在
        "不动 Runner.emit 调用约定" 与 "populate 顶层列" 之间的取舍，
        如实记在这里，不是遗漏。
        """
        self.seq += 1
        payload_snapshot = json.loads(json.dumps(payload, ensure_ascii=False))
        db.add(RunEvent(tenant_id=self.tenant_id, run_id=self.run_id,
                        seq=self.seq, type=type_, payload=payload_snapshot))
        await db.flush()
        self._pending_events.append({
            "seq": self.seq,
            "type": type_,
            "payload": payload_snapshot,
        })

    async def _commit(self, db) -> None:
        """Commit durable facts before publishing their buffered events."""
        try:
            await self._discipline.commit(db)
        except BaseException:
            self._pending_events.clear()
            raise
        if self._discipline.commits_transaction:
            await self.publish_committed_events()

    async def publish_committed_events(self) -> None:
        """Best-effort relay for events whose database transaction committed."""
        events, self._pending_events = self._pending_events, []
        for item in events:
            try:
                if settings.EVENT_BUS == "kafka":
                    from thor.data.eventbus.bus import (
                        build_run_event,
                        publish_run_event,
                    )
                    event = build_run_event(
                        run_id=self.run_id,
                        tenant_id=self.tenant_id,
                        seq=item["seq"],
                        event_type=item["type"],
                        payload=item["payload"],
                        workspace_id=self.workspace_id or None,
                        env="prod",
                    )
                    await publish_run_event(event)
                else:
                    legacy = json.dumps(item, ensure_ascii=False)
                    await redis_client.publish(
                        f"tenant:{self.tenant_id}:run:{self.run_id}:events",
                        legacy,
                    )
            except Exception:
                log.warning(
                    "committed run event relay unavailable; run_id=%s seq=%s",
                    self.run_id, item["seq"],
                )

    async def _load_event_seq(self, db) -> int:
        return await db.scalar(select(func.coalesce(func.max(RunEvent.seq), 0))
                               .where(RunEvent.run_id == self.run_id)) or 0

    async def _check_cancel(self):
        if await redis_client.get(f"cancel:run:{self.run_id}"):
            raise RunCancelled()

    async def _load_agent_registry(self, db):
        """Resolve only Agents bound to this execution's application."""
        return await AgentRegistry.load(
            db, self.tenant_id, application_id=self.application_id)

    @staticmethod
    def _is_delegation(run: Run) -> bool:
        execution_mode = getattr(
            run, "execution_mode", RunExecutionMode.interactive)
        mode = getattr(execution_mode, "value", execution_mode)
        return mode == RunExecutionMode.delegation.value

    @classmethod
    def _delegation_input(cls, run: Run) -> dict:
        payload = run.input_payload
        required = {"schema_version", "question", "caller", "max_turns"}
        if (not cls._is_delegation(run)
                or not isinstance(payload, dict)
                or set(payload) != required
                or isinstance(payload.get("schema_version"), bool)
                or payload.get("schema_version") != 1
                or not isinstance(payload.get("question"), str)
                or not payload["question"].strip()
                or isinstance(payload.get("max_turns"), bool)
                or payload.get("max_turns") != 8):
            raise ValueError("delegation input payload is invalid")
        caller = payload.get("caller")
        if (not isinstance(caller, dict)
                or set(caller) != {
                    "run_id", "tool_call_id", "agent_name", "turn"}
                or any(not isinstance(caller.get(field), str)
                       or not caller[field].strip()
                       for field in ("run_id", "tool_call_id", "agent_name"))
                or isinstance(caller.get("turn"), bool)
                or not isinstance(caller.get("turn"), int)
                or caller["turn"] < 0):
            raise ValueError("delegation input caller is invalid")
        return {
            "schema_version": 1,
            "question": payload["question"].strip(),
            "caller": dict(caller),
            "max_turns": 8,
        }

    @classmethod
    def _select_agent(cls, agents, run: Run, name: str):
        if cls._is_delegation(run):
            agent = agents.get_exact(name)
            if agent is None:
                raise GuardrailBlocked(
                    "delegation target is no longer enabled")
            return agent
        return agents.get(name)

    async def _validate_delegation_identity(
            self, db, run: Run, agents) -> None:
        payload = self._delegation_input(run)
        target_name = str((run.agent_config or {}).get("agent") or "").strip()
        target = agents.get_exact(target_name)
        if target is None or target.name not in agents.agent_tools:
            raise GuardrailBlocked(
                "delegation target authorization was revoked")
        child_invocation = await db.scalar(select(ExecutionInvocation).where(
            ExecutionInvocation.id == run.invocation_id,
            ExecutionInvocation.tenant_id == self.tenant_id,
        ))
        child_session = await db.scalar(select(Session).where(
            Session.id == run.session_id,
            Session.tenant_id == self.tenant_id,
        ))
        caller = payload["caller"]
        parent = await db.scalar(select(Run).where(
            Run.id == caller["run_id"],
            Run.tenant_id == self.tenant_id,
        ))
        if child_invocation is None or child_session is None or parent is None:
            raise GuardrailBlocked("delegation identity graph is incomplete")
        parent_invocation = await db.scalar(select(ExecutionInvocation).where(
            ExecutionInvocation.id == child_invocation.parent_invocation_id,
            ExecutionInvocation.tenant_id == self.tenant_id,
        ))
        parent_session = await db.scalar(select(Session).where(
            Session.id == parent.session_id,
            Session.tenant_id == self.tenant_id,
        ))
        wait = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.tenant_id == self.tenant_id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.parent_execution_id == parent.id,
            ExecutionWait.parent_node_id == caller["tool_call_id"],
            ExecutionWait.child_execution_kind == "run",
            ExecutionWait.child_execution_id == run.id,
            ExecutionWait.invocation_id == child_invocation.id,
        ))
        if (
            parent_invocation is None
            or parent_session is None
            or wait is None
            or run.agent_config != {"agent": target.name}
            or self.application_id != run.application_id
            or child_invocation.execution_kind != "run"
            or child_invocation.execution_id != run.id
            or child_invocation.target_kind != "agent"
            or child_invocation.target_id != target.definition_id
            or child_invocation.callsite_id
            != f"agent-tool:{caller['tool_call_id']}"
            or child_invocation.root_invocation_id
            != parent_invocation.root_invocation_id
            or child_invocation.application_id != run.application_id
            or parent_invocation.id != parent.invocation_id
            or parent_invocation.execution_kind != "run"
            or parent_invocation.execution_id != parent.id
            or parent_invocation.application_id != run.application_id
            or child_session.id != parent_session.id
            or child_session.user_id != run.user_id
            or parent.user_id != run.user_id
            or child_session.application_id != run.application_id
            or parent.application_id != run.application_id
            or child_session.workspace_id != self.workspace_id
            or wait.status not in {"pending", "ready"}
        ):
            raise GuardrailBlocked("delegation identity graph is inconsistent")
        try:
            depth = await invocation_depth(
                db,
                tenant_id=self.tenant_id,
                invocation_id=child_invocation.id,
                max_nodes=max(
                    int(settings.AGENT_DELEGATION_MAX_DEPTH) + 2, 2),
            )
        except InvocationIdentityError as exc:
            raise GuardrailBlocked(
                "delegation invocation lineage is invalid") from exc
        if depth < 1 or depth > int(settings.AGENT_DELEGATION_MAX_DEPTH):
            raise GuardrailBlocked(
                "delegation invocation depth is invalid")

    async def execute(self, *, resume: bool = False,
                      dispatch_generation: int = 0,
                      manual_resume: bool = False) -> str:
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
                    self.run_context = RunExecutionContext(
                        identity=RunIdentity(
                            tenant_id=self.tenant_id, run_id=self.run_id,
                            session_id=run.session_id or "",
                            workspace_id=self.workspace_id,
                            user_id=run.user_id or ""),
                        versions=self.run_context.versions,
                        effect_signals=self.run_context.effect_signals)
                    self.seq = await self._load_event_seq(db)
                    if (isinstance(dispatch_generation, bool)
                            or not isinstance(dispatch_generation, int)
                            or dispatch_generation < 0):
                        return RunOutcome.STALE
                    system_resume = bool(
                        resume and not manual_resume
                        and dispatch_generation > 0)
                    if system_resume:
                        checkpoint = await load_checkpoint(db, self.run_id)
                        if (dispatch_generation != int(
                                    run.dispatch_generation or 0)
                                or checkpoint is None
                                or checkpoint.data.get("_schema") != 4):
                            return RunOutcome.STALE
                        try:
                            pending_batch = normalize_pending_tool_batch(
                                checkpoint.data.get("pending_tool_batch"))
                            completed_receipt = (
                                normalize_completed_tool_batch_receipt(
                                    checkpoint.data.get(
                                        "completed_tool_batch_receipt")))
                        except (TypeError, ValueError):
                            return RunOutcome.STALE
                        if run.status == RunStatus.waiting_children:
                            if pending_batch is None:
                                return RunOutcome.STALE
                            pending_call = pending_batch["calls"][
                                pending_batch["cursor"]]
                            resume_wait = await db.scalar(select(
                                ExecutionWait).where(
                                    ExecutionWait.tenant_id == self.tenant_id,
                                    ExecutionWait.parent_execution_kind == "run",
                                    ExecutionWait.parent_execution_id == run.id,
                                    ExecutionWait.parent_node_id
                                    == pending_call["id"],
                                    ExecutionWait.child_execution_kind == "run",
                                    ExecutionWait.resume_generation
                                    == dispatch_generation,
                                    ExecutionWait.status == "ready",
                                ))
                            if (pending_call["state"] != "waiting"
                                    or resume_wait is None):
                                return RunOutcome.STALE
                            async with self._discipline.lock():
                                try:
                                    await transition(
                                        db, self.run_id,
                                        "waiting_children", "queued",
                                        reason="delegation result ready",
                                        commit=False)
                                    await transition(
                                        db, self.run_id, "queued", "running",
                                        reason="system resume", commit=False)
                                except StaleTransition:
                                    await db.rollback()
                                    return RunOutcome.STALE
                                run.trace_id = format(
                                    span.get_span_context().trace_id, "032x")
                        elif run.status == RunStatus.running:
                            consumed_wait = await db.scalar(select(
                                ExecutionWait).where(
                                    ExecutionWait.tenant_id == self.tenant_id,
                                    ExecutionWait.parent_execution_kind == "run",
                                    ExecutionWait.parent_execution_id == run.id,
                                    ExecutionWait.child_execution_kind == "run",
                                    ExecutionWait.resume_generation
                                    == dispatch_generation,
                                    ExecutionWait.status == "consumed",
                                ))
                            if consumed_wait is None:
                                return RunOutcome.STALE
                            batch_for_proof = pending_batch
                            if (batch_for_proof is None
                                    and completed_receipt is not None):
                                batch_for_proof = completed_receipt["batch"]
                            consumed_call_completed = False
                            if batch_for_proof is not None:
                                consumed_call_completed = any(
                                    item["id"]
                                    == consumed_wait.parent_node_id
                                    and item["state"] == "completed"
                                    for item in batch_for_proof["calls"]
                                )
                            if not consumed_call_completed:
                                history_for_proof = (
                                    checkpoint.data.get("messages")
                                    or checkpoint.data.get("history") or [])
                                consumed_call_completed = (
                                    self._history_has_tool_result(
                                        history_for_proof,
                                        consumed_wait.parent_node_id))
                            if not consumed_call_completed:
                                return RunOutcome.STALE
                            run.trace_id = format(
                                span.get_span_context().trace_id, "032x")
                        else:
                            return RunOutcome.STALE
                    elif run.status not in (
                            RunStatus.queued, RunStatus.running,
                            RunStatus.paused):
                        return run.status.value

                    if not system_resume and run.status == RunStatus.queued:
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
                            await self._commit(db)

                    usage = UsageMeter(self.tenant_id, self.workspace_id, self.run_id)
                    try:
                        policy = await PolicyService.get(db, self.tenant_id)
                        # 3C6-1 转-2 接线：工具解析收敛到
                        # tool_registry_bridge 的双态入口——默认返回旧表
                        # ToolRegistry.for_tenant(policy) 视图（与改造前逐字节
                        # 一致），MAP_TOOL_REGISTRY_UNIFIED 开启时返回统一注册表
                        # 的适配视图。切换决策归审查侧。
                        tools = await resolve_tool_registry(
                            policy, self.application_id)
                        agents = await self._load_agent_registry(db)
                        if self._is_delegation(run):
                            await self._validate_delegation_identity(
                                db, run, agents)
                        if resume:
                            restored = await self._restore_from_checkpoint(
                                db, run, agents, usage)
                            if restored:
                                current, turn, history = restored
                            else:
                                log.warning(
                                    "resume without checkpoint run=%s, cold start",
                                    self.run_id)
                                current = self._select_agent(
                                    agents, run, run.agent_config.get(
                                        "agent", agents.default_name))
                                turn, history = 0, await self._build_history(
                                    db, run, current, tools=tools)
                        else:
                            state = await StateService.load(
                                db, self.tenant_id, self.run_id)
                            if state and state.history:
                                current = self._select_agent(
                                    agents, run, state.current_agent)
                                turn, history = state.turn, state.history
                                await self.emit(db, "run.resumed", {
                                    "agent": current.name,
                                    "turn": turn,
                                })
                            else:
                                current = self._select_agent(
                                    agents, run, run.agent_config.get(
                                        "agent", agents.default_name))
                                turn = 0
                                history = await self._build_history(
                                    db, run, current, tools=tools)

                        loop_outcome = await self._agent_loop(
                            db, run, agents, current, tools, policy, usage, history, turn)
                        if loop_outcome in {
                                RunOutcome.PAUSED, RunOutcome.WAITING}:
                            outcome = loop_outcome
                        else:
                            await StateService.clear(db, self.tenant_id, self.run_id)
                            outcome = loop_outcome or RunOutcome.COMPLETED
                    except RunCancelled:
                        if self._is_delegation(run):
                            await self._finish_delegation_cancelled(
                                db, run, usage)
                        else:
                            async with self._discipline.lock():
                                try:
                                    await transition(
                                        db, self.run_id, run.status.value,
                                        "cancelled", reason="user cancel",
                                        commit=False)
                                except StaleTransition:
                                    pass
                                await self.emit(db, "run.cancelled", {})
                                await self._commit(db)
                        outcome = RunOutcome.CANCELLED
                    except GuardrailBlocked as e:
                        await self._fail(db, run, f"guardrail blocked: {e}", usage)
                        outcome = RunOutcome.FAILED
                    except Exception as e:
                        log.exception("run %s failed", self.run_id)
                        await self._fail(db, run, str(e), usage)
                        outcome = RunOutcome.FAILED
                    finally:
                        if outcome not in {
                                RunOutcome.PAUSED, RunOutcome.WAITING}:
                            await SandboxManager.release_for_run(
                                self.tenant_id, run.session_id, usage)
                            async with self._discipline.lock():
                                await usage.flush(db)
                                run.usage = usage.snapshot()
                                if outcome != RunOutcome.CANCELLED:
                                    refreshed = await db.get(Run, self.run_id)
                                    if refreshed and refreshed.status.value not in TERMINAL:
                                        run.finished_at = datetime.utcnow()
                                await self._commit(db)
                        else:
                            await SandboxManager.release_for_run(
                                self.tenant_id, run.session_id, usage)
                            async with self._discipline.lock():
                                await usage.flush(db)
                                run.usage = usage.snapshot()
                                await self._commit(db)
        finally:
            await self.pause_ctl.stop()
        return outcome

    async def _agent_loop(self, db, run, agents, current, tools,
                          policy, usage, history, start_turn=0) -> str:
        self._loop_ctx = {
            "current": current,
            "turn": start_turn,
            "history": history,
            "usage": usage,
        }
        pending_outcome, current = await self._resume_pending_delegation(
            db, run, agents, current, tools, policy, usage, history)
        self._loop_ctx["current"] = current
        if pending_outcome is not None:
            return pending_outcome
        if self._completed_tool_batch_receipt is not None:
            receipt = normalize_completed_tool_batch_receipt(
                self._completed_tool_batch_receipt)
            completed_batch = receipt["batch"]
            next_turn = completed_batch["turn"] + 1
            completed_reasoning = str(
                completed_batch["assistant_message"].get("content") or "")
            if settings.LOOP_ENGINE_EVIDENCE_ENABLED:
                schemas = tools.schemas(only=current.tool_names) \
                    + agents.virtual_tool_schemas(current)
                await self._record_evidence(
                    db,
                    current,
                    schemas,
                    completed_reasoning,
                    self._restore_batch_evidence(completed_batch),
                )
            if settings.LOOP_ENGINE_TERMINATION_ENABLED:
                decision = _evaluate_termination(
                    turn=completed_batch["turn"],
                    cost_usd_spent=usage.cost_usd,
                    max_turns=settings.MAX_AGENT_TURNS,
                    max_cost_usd_setting=(
                        settings.LOOP_ENGINE_MAX_COST_USD),
                )
                if decision.should_stop:
                    await self.emit(db, "loop.terminated", {
                        "reason": decision.reason,
                        "turn": completed_batch["turn"],
                        "cost_usd": usage.cost_usd,
                    })
                    await self._finish(
                        db, run, completed_reasoning, usage)
                    return RunOutcome.COMPLETED
            await self._save_pending_tool_batch(
                db, None,
                current_agent=current.name,
                turn=next_turn,
                history=history,
                usage_partial=usage.snapshot(),
            )
            start_turn = max(start_turn, next_turn)
        # 范式选路点（批次F 收口任务二，docs/phase2/plan.md §6 指标）：
        # 默认（run.agent_config 未配置 paradigm，或配置成非法值）解析为
        # LoopParadigm.REACT，直接落到下面这条现有硬编码循环——逐字节不
        # 变，这也是为什么选路判断放在 for 循环之外只做一次，而不是每轮
        # 都判一次：不这样做的话，哪怕只是多一次 dict.get + 枚举比较，都
        # 不叫"零行为变化"意义上的绝对零开销，虽然实际不影响可观察行为，
        # 但把它放在循环外是更干净的写法。
        #
        # 只在从头开始（start_turn == 0）时才可能走非 REACT 分支——见
        # _agent_loop_via_strategy 文档字符串"诚实的范围边界"一节：四种
        # 策略的 run() 是一次性整体执行的形状，不是逐轮可恢复的单元，断点
        # 续跑（start_turn > 0，来自暂停恢复/checkpoint）时统一退回 REACT
        # 硬编码循环从当前 turn 继续跑，不会重新执行整个策略。
        paradigm = self._resolve_paradigm(run)
        if paradigm is not LoopParadigm.REACT and start_turn == 0:
            await self._check_cancel()
            final_content = await self._agent_loop_via_strategy(
                db, run, current, tools, policy, usage, history, paradigm)
            await self._finish(db, run, final_content, usage)
            return RunOutcome.COMPLETED

        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        paused_from = "running"
        self._loop_ctx = {"current": current, "turn": start_turn, "history": history, "usage": usage}
        max_turns = (self._delegation_input(run)["max_turns"]
                     if self._is_delegation(run)
                     else settings.MAX_AGENT_TURNS)
        for turn in range(start_turn, max_turns):
            self._loop_ctx.update({"current": current, "turn": turn, "history": history, "usage": usage})
            await self._check_cancel()
            if reason := await self.pause_ctl.pause_requested():
                await self._do_pause(db, run, current, turn, history,
                                     paused_from=paused_from, reason=reason, usage=usage)
                return RunOutcome.PAUSED

            async with self._discipline.lock():
                checkpoint = await StateService.checkpoint(
                    db, self.tenant_id, self.run_id,
                    current_agent=current.name, turn=turn,
                    history=history, seq=self.seq,
                    usage_partial=usage.snapshot(),
                    pending_tool_call=self._pending_approval,
                    pending_tool_batch=self._pending_tool_batch,
                    completed_tool_batch_receipt=(
                        self._completed_tool_batch_receipt
                    ),
                    tool_results=self._tool_results, commit=False,
                )
                await self._commit(db)
                if checkpoint is not None:
                    self._publish_checkpoint_version(checkpoint.version)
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
                _model_call_started = time.monotonic()
                result = await router.chat(current.model, history, schemas,
                                           on_delta=on_delta,
                                           on_provider=on_provider,
                                           tenant_id=self.tenant_id,
                                           tenant_token=tenant_token)
                _model_call_latency_ms = int(
                    (time.monotonic() - _model_call_started) * 1000)
            usage.add_tokens(result.usage, model=current.model,
                             provider=result.provider, cost_usd=result.cost_usd)
            await usage.check_token_quota(policy)
            await BudgetGuard.settle(self.tenant_id, self.run_id, est_cost, result.cost_usd)
            await CostTimeseries.record(self.tenant_id, result.cost_usd)
            # 3A5-1a：model.call step 事件——tokens_in/out + cost_usd +
            # latency_ms + model 名，紧随 usage 记账之后发，与
            # Run.usage（UsageMeter.add_tokens 的累计口径）同源同值，
            # 保证「跨 run 汇总 model.call 应与 Run.usage 对账一致」
            # （batch3A-plan.md §7 约定）。
            await self.emit(db, "model.call", {
                "model": current.model, "provider": result.provider,
                "tokens_in": result.usage.get("prompt", 0),
                "tokens_out": result.usage.get("completion", 0),
                "cost_usd": result.cost_usd,
                "latency_ms": _model_call_latency_ms})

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
                    from thor.execution.shadow_eval import shadow_evaluate_run
                    await shadow_evaluate_run(
                        tenant_id=self.tenant_id, run_id=self.run_id,
                        history=list(history), tools=list(schemas),
                        model=current.model, tenant_token=tenant_token)
                return RunOutcome.COMPLETED

            history.append(result.as_message())

            delegated_batch = None
            if any(agents.parse_agent_tool(call.name)
                   for call in result.tool_calls):
                delegated_batch = normalize_pending_tool_batch({
                    "schema_version": 1,
                    "turn": turn,
                    "assistant_message": result.as_message(),
                    "calls": [{
                        "id": call.id,
                        "name": call.name,
                        "args": dict(call.args),
                        "state": "pending",
                        "result": None,
                    } for call in result.tool_calls],
                    "cursor": 0,
                    "evidence": [],
                })
                await self._save_pending_tool_batch(
                    db, delegated_batch,
                    current_agent=current.name,
                    turn=turn,
                    history=history,
                    usage_partial=usage.snapshot(),
                )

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
            # 判定逻辑已收进模块级 _parallel_eligible（批次F 收口任务一），
            # 与 workflow.py 经 Runner.run_agent_turns 共享同一份——这里只
            # 是把原来的内联表达式换成对它的调用，exclude 闭包携带 ReAct
            # 循环特有的三条排除判据（缓存命中/handoff/子agent），判定结果
            # 与改造前逐字节一致。
            use_parallel = _parallel_eligible(
                result.tool_calls,
                enabled=settings.LOOP_ENGINE_PARALLEL_TOOLS,
                whitelist=_PARALLEL_SAFE_TOOLS,
                requires_approval=lambda name: tools.requires_approval(name, policy),
                exclude=lambda c: (
                    self._history_has_tool_result(history, c.id)
                    or bool(agents.parse_handoff(c.name))
                    or bool(agents.parse_agent_tool(c.name))))
            # 批次F wave-7 任务R：只有开关打开时才真的构造 collector 并
            # 把它传进各分支——关闭时全程传 None，_execute_tool 等方法的
            # 证据收集分支整体跳过，本轮不产生任何 evidence 相关的额外
            # 状态或事件。
            turn_evidence = _TurnEvidenceCollector() \
                if (settings.LOOP_ENGINE_EVIDENCE_ENABLED
                    or delegated_batch is not None) else None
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
                for call_index, call in enumerate(result.tool_calls):
                    await self._check_cancel()
                    if self._history_has_tool_result(history, call.id):
                        continue
                    target = agents.parse_handoff(call.name)
                    if target:
                        current = agents.get(target)
                        await self.emit(db, "agent.handoff",
                                        {"to": target, "reason": call.args.get("reason", "")})
                        handoff_output = json.dumps({"handoff": target, "ok": True})
                        handoff_message = {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": handoff_output,
                        }
                        history.append(handoff_message)
                        if turn_evidence is not None:
                            # handoff 不经过工具注册表，也没有审批概念——
                            # approval_required/obtained 如实记 False。
                            turn_evidence.tool_calls.append(ToolCallEvidence(
                                name=call.name, version=_EVIDENCE_TOOL_VERSION,
                                args=dict(call.args),
                                result=_evidence_result_dict(handoff_output),
                                approval_required=False, approval_obtained=False))
                        if delegated_batch is not None:
                            handoff_record = turn_evidence.tool_calls[-1]
                            await self._save_pending_tool_batch(
                                db, self._pending_tool_batch,
                                current_agent=current.name,
                                turn=turn,
                                history=history,
                                usage_partial=usage.snapshot(),
                                completed_call_id=call.id,
                                result=handoff_message,
                                evidence=[self._pending_batch_evidence(
                                    tool_call_id=call.id,
                                    kind="agent_handoff",
                                    record=handoff_record,
                                    collector=turn_evidence,
                                    target=target,
                                )],
                            )
                        continue
                    sub = agents.parse_agent_tool(call.name)
                    if sub:
                        batch = normalize_pending_tool_batch(
                            self._pending_tool_batch)
                        if (batch is None
                                or batch["cursor"] != call_index
                                or batch["calls"][call_index]["id"] != call.id):
                            raise ValueError(
                                "delegation batch cursor is inconsistent")
                        prior_results = {
                            item["id"]: copy.deepcopy(item["result"])
                            for item in batch["calls"][:call_index]
                        }
                        async with self._discipline.lock():
                            delegation = await AgentDelegationService.start(
                                db,
                                tenant_id=self.tenant_id,
                                workspace_id=self.workspace_id,
                                parent_run_id=run.id,
                                caller_invocation_id=run.invocation_id,
                                caller_agent_name=current.name,
                                target_agent_name=sub,
                                question=str(
                                    call.args.get("question") or "").strip(),
                                tool_call_id=call.id,
                                turn=turn,
                                assistant_message=batch["assistant_message"],
                                ordered_calls=[{
                                    "id": item.id,
                                    "name": item.name,
                                    "args": dict(item.args),
                                } for item in result.tool_calls],
                                cursor=call_index,
                                prior_results=prior_results,
                                prior_evidence=copy.deepcopy(batch["evidence"]),
                                history=history,
                                seq=self.seq,
                                usage_partial=usage.snapshot(),
                                tool_results=self._tool_results,
                                commit_transaction=False,
                            )
                            waiting_batch = copy.deepcopy(batch)
                            waiting_batch["calls"][call_index]["state"] = (
                                "waiting")
                            waiting_batch = normalize_pending_tool_batch(
                                waiting_batch)
                            await self.emit(db, "agent.tool.start", {
                                "agent": sub,
                                "question": "[delegated]",
                                "call_id": call.id,
                                "child_run_id": delegation.child_run_id,
                            })
                            await self.emit(db, "agent.delegation.created", {
                                "child_run_id": delegation.child_run_id,
                                "child_invocation_id": (
                                    delegation.child_invocation_id),
                                "wait_id": delegation.wait_id,
                                "target": sub,
                                "generation": delegation.resume_generation,
                            })
                            await self.emit(db, "agent.delegation.waiting", {
                                "child_run_id": delegation.child_run_id,
                                "wait_id": delegation.wait_id,
                                "target": sub,
                                "generation": delegation.resume_generation,
                            })
                            await self._commit(db)
                            self._publish_pending_tool_batch({
                                "schema_version": 1,
                                "checkpoint_version": (
                                    delegation.checkpoint_version),
                                "pending_tool_batch": waiting_batch,
                                "completed_tool_batch_receipt": None,
                            })
                        return RunOutcome.WAITING
                    if turn_evidence is not None:
                        evidence_count = len(turn_evidence.tool_calls)
                        output = await self._execute_tool(
                            db, run, tools, policy, usage, call, evidence=turn_evidence)
                    else:
                        evidence_count = 0
                        output = await self._execute_tool(db, run, tools, policy, usage, call)
                    tool_message = {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": output,
                    }
                    history.append(tool_message)
                    if delegated_batch is not None:
                        if len(turn_evidence.tool_calls) != evidence_count + 1:
                            raise ValueError(
                                "tool execution produced invalid batch evidence")
                        await self._save_pending_tool_batch(
                            db, self._pending_tool_batch,
                            current_agent=current.name,
                            turn=turn,
                            history=history,
                            usage_partial=usage.snapshot(),
                            completed_call_id=call.id,
                            result=tool_message,
                            evidence=[self._pending_batch_evidence(
                                tool_call_id=call.id,
                                kind="tool_result",
                                record=turn_evidence.tool_calls[-1],
                                collector=turn_evidence,
                            )],
                        )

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
                # 参数构造已收进模块级 _evaluate_termination（批次F 收口
                # 任务一），与 workflow.py 经 Runner.run_agent_turns 共享
                # 同一份——行为与改造前逐字节一致。
                decision = _evaluate_termination(
                    turn=turn, cost_usd_spent=usage.cost_usd,
                    max_turns=settings.MAX_AGENT_TURNS,
                    max_cost_usd_setting=settings.LOOP_ENGINE_MAX_COST_USD)
                if decision.should_stop:
                    await self.emit(db, "loop.terminated",
                                    {"reason": decision.reason, "turn": turn,
                                     "cost_usd": usage.cost_usd})
                    await self._finish(db, run, result.content, usage)
                    return RunOutcome.COMPLETED

        await self._fail(db, run, "max agent turns exceeded", usage)
        return RunOutcome.FAILED

    async def _resume_pending_delegation(
            self, db, run, agents, current, tools, policy, usage,
            history) -> tuple[str | None, object]:
        batch = normalize_pending_tool_batch(self._pending_tool_batch)
        if batch is None:
            return None, current

        while batch is not None:
            self._loop_ctx.update({
                "current": current,
                "turn": batch["turn"],
                "history": history,
                "usage": usage,
            })
            cursor = batch["cursor"]
            call_data = batch["calls"][cursor]
            call = ToolCall(
                call_data["id"], call_data["name"],
                copy.deepcopy(call_data["args"]))
            if call_data["state"] == "waiting":
                wait_query = select(ExecutionWait).where(
                    ExecutionWait.tenant_id == self.tenant_id,
                    ExecutionWait.parent_execution_kind == "run",
                    ExecutionWait.parent_execution_id == run.id,
                    ExecutionWait.parent_node_id == call.id,
                    ExecutionWait.child_execution_kind == "run",
                )
                if db.get_bind().dialect.name == "postgresql":
                    wait_query = wait_query.with_for_update()
                wait = await db.scalar(wait_query)
                if wait is None:
                    raise ValueError("delegation wait is missing")
                generation = int(run.dispatch_generation or 0)
                if (generation < 1
                        or wait.resume_generation != generation
                        or wait.status not in {"pending", "ready"}):
                    raise ValueError(
                        "delegation wait identity is inconsistent")
                if wait.status == "pending":
                    return RunOutcome.WAITING, current
                await ExecutionWaitService.validate_ready_run_wait(
                    db, parent=run, wait=wait)
                result = copy.deepcopy(wait.result)
                if (not isinstance(result, dict)
                        or result.get("schema_version") != 1
                        or result.get("status") != wait.result_status
                        or result.get("status") not in {
                            "completed", "failed", "cancelled", "timed_out"}
                        or not isinstance(result.get("content"), str)
                        or not isinstance(result.get("error"), dict)):
                    raise ValueError("delegation wait result is invalid")
                tool_message = {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(
                        result, ensure_ascii=False, sort_keys=True),
                }
                if not self._history_has_tool_result(history, call.id):
                    history.append(tool_message)
                result_collector = _TurnEvidenceCollector()
                result_record = ToolCallEvidence(
                    name=call.name,
                    version=_EVIDENCE_TOOL_VERSION,
                    args=dict(call.args),
                    result=copy.deepcopy(result),
                    approval_required=False,
                    approval_obtained=False,
                )
                result_collector.tool_calls.append(result_record)
                evidence = [self._pending_batch_evidence(
                    tool_call_id=call.id,
                    kind="agent_delegation_result",
                    record=result_record,
                    collector=result_collector,
                    child_run_id=wait.child_execution_id,
                    wait_id=wait.id,
                    status=wait.result_status,
                )]
                async with self._discipline.lock():
                    publication = await self._save_pending_tool_batch(
                        db, batch,
                        current_agent=current.name,
                        turn=batch["turn"],
                        history=history,
                        usage_partial=usage.snapshot(),
                        completed_call_id=call.id,
                        result=tool_message,
                        evidence=evidence,
                        commit=False,
                    )
                    wait.status = "consumed"
                    wait.consumed_at = datetime.utcnow()
                    await self.emit(db, "agent.tool.end", {
                        "agent": agents.parse_agent_tool(call.name),
                        "answer": wait.result_status,
                        "call_id": call.id,
                        "child_run_id": wait.child_execution_id,
                    })
                    await self.emit(db, "agent.delegation.resumed", {
                        "child_run_id": wait.child_execution_id,
                        "wait_id": wait.id,
                        "target": agents.parse_agent_tool(call.name),
                        "generation": generation,
                    })
                    await self.emit(db, "agent.delegation.result", {
                        "child_run_id": wait.child_execution_id,
                        "wait_id": wait.id,
                        "target": agents.parse_agent_tool(call.name),
                        "status": wait.result_status,
                        "generation": generation,
                    })
                    await self._commit(db)
                    self._publish_pending_tool_batch(publication)
                batch = normalize_pending_tool_batch(
                    self._pending_tool_batch)
                continue

            await self._check_cancel()
            call_collector = _TurnEvidenceCollector()
            target = agents.parse_handoff(call.name)
            if target:
                current = agents.get(target)
                self._loop_ctx["current"] = current
                await self.emit(db, "agent.handoff", {
                    "to": target,
                    "reason": call.args.get("reason", ""),
                })
                output = json.dumps({"handoff": target, "ok": True})
                call_collector.tool_calls.append(ToolCallEvidence(
                    name=call.name,
                    version=_EVIDENCE_TOOL_VERSION,
                    args=dict(call.args),
                    result=_evidence_result_dict(output),
                    approval_required=False,
                    approval_obtained=False,
                ))
                evidence_kind = "agent_handoff"
                evidence_metadata = {"target": target}
            else:
                sub = agents.parse_agent_tool(call.name)
                if sub:
                    prior_results = {
                        item["id"]: copy.deepcopy(item["result"])
                        for item in batch["calls"][:cursor]
                    }
                    async with self._discipline.lock():
                        delegation = await AgentDelegationService.start(
                            db,
                            tenant_id=self.tenant_id,
                            workspace_id=self.workspace_id,
                            parent_run_id=run.id,
                            caller_invocation_id=run.invocation_id,
                            caller_agent_name=current.name,
                            target_agent_name=sub,
                            question=str(
                                call.args.get("question") or "").strip(),
                            tool_call_id=call.id,
                            turn=batch["turn"],
                            assistant_message=batch["assistant_message"],
                            ordered_calls=[{
                                "id": item["id"],
                                "name": item["name"],
                                "args": copy.deepcopy(item["args"]),
                            } for item in batch["calls"]],
                            cursor=cursor,
                            prior_results=prior_results,
                            prior_evidence=copy.deepcopy(batch["evidence"]),
                            history=history,
                            seq=self.seq,
                            usage_partial=usage.snapshot(),
                            tool_results=self._tool_results,
                            commit_transaction=False,
                        )
                        waiting_batch = copy.deepcopy(batch)
                        waiting_batch["calls"][cursor]["state"] = "waiting"
                        await self.emit(db, "agent.tool.start", {
                            "agent": sub,
                            "question": "[delegated]",
                            "call_id": call.id,
                            "child_run_id": delegation.child_run_id,
                        })
                        await self.emit(db, "agent.delegation.created", {
                            "child_run_id": delegation.child_run_id,
                            "child_invocation_id": (
                                delegation.child_invocation_id),
                            "wait_id": delegation.wait_id,
                            "target": sub,
                            "generation": delegation.resume_generation,
                        })
                        await self.emit(db, "agent.delegation.waiting", {
                            "child_run_id": delegation.child_run_id,
                            "wait_id": delegation.wait_id,
                            "target": sub,
                            "generation": delegation.resume_generation,
                        })
                        await self._commit(db)
                        self._publish_pending_tool_batch({
                            "schema_version": 1,
                            "checkpoint_version": (
                                delegation.checkpoint_version),
                            "pending_tool_batch": waiting_batch,
                            "completed_tool_batch_receipt": None,
                        })
                    return RunOutcome.WAITING, current
                output = await self._execute_tool(
                    db, run, tools, policy, usage, call,
                    evidence=call_collector)
                evidence_kind = "tool_result"
                evidence_metadata = {}

            tool_message = {
                "role": "tool",
                "tool_call_id": call.id,
                "content": output,
            }
            if not self._history_has_tool_result(history, call.id):
                history.append(tool_message)
            await self._save_pending_tool_batch(
                db, batch,
                current_agent=current.name,
                turn=batch["turn"],
                history=history,
                usage_partial=usage.snapshot(),
                completed_call_id=call.id,
                result=tool_message,
                evidence=[self._pending_batch_evidence(
                    tool_call_id=call.id,
                    kind=evidence_kind,
                    record=call_collector.tool_calls[-1],
                    collector=call_collector,
                    **evidence_metadata,
                )],
            )
            batch = normalize_pending_tool_batch(self._pending_tool_batch)
        return None, current

    def _resolve_paradigm(self, run) -> LoopParadigm:
        """范式选路点（批次F 收口任务二）：读取 per-run 配置字段
        ``run.agent_config["paradigm"]``。缺省（未配置/空串）或值不是
        ``LoopParadigm`` 的合法成员，都判定为 ``LoopParadigm.REACT``——
        这是当前硬编码循环对应的范式标识，"未配置"与"显式配置成 react"
        因此完全等价，都走同一条路径。

        RSI 可优化的口（留给将来，非本次任务范围）：L-A 结构级参数优化
        以后如果想把"该用哪种循环范式"也纳入自动调参候选，只需要让
        self-improve pipeline 按任务类型/历史表现挑选一个值写回
        ``agent_config["paradigm"]``——这条选路本身不用改，读的就是这个
        字段。本次不实现自动选择逻辑本身（那是 engine/rsi/ 的职责，本次
        任务边界明确不含 engine/rsi/**）。
        """
        raw = (run.agent_config or {}).get("paradigm")
        if not raw:
            return LoopParadigm.REACT
        try:
            return LoopParadigm(str(raw))
        except ValueError:
            log.warning("run %s: unknown loop paradigm %r, falling back to react",
                       self.run_id, raw)
            return LoopParadigm.REACT

    async def _agent_loop_via_strategy(self, db, run, current, tools, policy,
                                       usage, history, paradigm) -> str:
        """``_resolve_paradigm`` 选出非 REACT 范式时的执行分支：真正实例化
        对应的 ``engine/loop/{plan_execute,reflexion,debate}.py`` 策略
        （均已有完整实现+独立测试，见 tests/test_engine_loop_strategies.py）
        并驱动它跑完整个决策循环——不是把 ReAct 硬编码循环的形状强行套
        用到别的范式上，也不是重新发明一遍这几个策略已经实现过的逻辑。

        安全语义不因换范式而降级：工具执行/审批/Guardrail/Critic 全部
        复用生产的 ``self._execute_tool``（与 REACT 路径同一实现），模型
        调用复用同一个 ``ModelRouter``，usage/cost 记账方式相同。

        诚实的范围边界（本次接线不含，注释说明留给后来者，而不是假装
        已经做到）：
        - 这四种策略的 ``run()`` 是"一次性整体执行"的形状（见各自模块
          docstring：Plan-Execute 一次定完整计划，Reflexion/Debate 内部
          自己控制重试/候选轮次），不像 ReAct 每轮都可以被外部打断。
          ``PauseController``/``StateService`` 逐轮 checkpoint 这两项
          REACT 路径特有的中途可恢复能力，在非 REACT 范式下退化为"整个
          策略跑完前不可中途暂停恢复"（``_agent_loop`` 调用处只在进入
          这个分支前检查一次取消请求）。这是范式本身的设计形状决定的，
          不是接线遗漏；真要做到细粒度可恢复，要等这些策略自己暴露分步
          API——不在本次任务范围（engine/loop/ 的这几个策略实现本身也
          不该为了这个改）。
        - ``LOOP_ENGINE_TERMINATION_ENABLED``/``LOOP_ENGINE_PARALLEL_
          TOOLS``/``LOOP_ENGINE_CRITIC_ENABLED``/``LOOP_ENGINE_EVIDENCE_
          ENABLED``/``LOOP_ENGINE_SHADOW_ENABLED`` 这几个 REACT 循环专用
          的旗标本次不接入这个分支——ReAct 已经有自己的三重终止条件
          （见 ``ReActStrategy.run`` 内部对 ``termination.evaluate`` 的调
          用，用的是策略自带的 ``TerminationPolicy`` 默认值，不是 Runner
          的 settings），Plan-Execute/Reflexion/Debate 各自的控制流形状
          （一次计划/批判重试上限/候选数）跟这几个旗标的语义不是一一对
          应关系，强行接入需要重新设计每个策略的内部循环，超出"给一个
          选路口"这次任务的范围。
        - 预算记账：不是逐轮 ``BudgetGuard.reserve``/``settle``（那是
          REACT 循环逐轮估算的形状），审批需要时仍会经过
          ``self._execute_tool`` 里已有的判定链，只是不做本次调用前的
          预算预留——同样是诚实列为未接入，不是悄悄跳过又不说。
        - handoff / 子agent：不传 ``agents.virtual_tool_schemas(current)``
          进 schema 集合，模型看不到 handoff/子agent 这两类虚拟工具，等
          价于这两个能力在这条分支下没有开放——与 workflow.py 统一路径
          （``_run_agent_unified``）现状一致，不是本次新引入的缺口。
        """
        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        schemas = tuple(tools.schemas(only=current.tool_names))

        async def _model_caller(messages, tool_schemas):
            if not await BillingService.check_monthly_quota(
                    db, self.tenant_id):
                raise GuardrailBlocked(
                    "monthly model token quota exceeded")
            _started = time.monotonic()
            result = await router.chat(current.model, list(messages),
                                       list(tool_schemas),
                                       tenant_id=self.tenant_id,
                                       tenant_token=tenant_token)
            _latency_ms = int((time.monotonic() - _started) * 1000)
            usage.add_tokens(result.usage, model=current.model,
                             provider=result.provider,
                             cost_usd=result.cost_usd)
            # 3A5-1a：非 REACT 范式（Plan-Execute/Reflexion/Debate）同样要
            # 落 model.call step 事件——见 _agent_loop 主循环同一注释，字段
            # 口径与那边一致，只是这里没有 model.provider/model.delta 的
            # 流式回调可借。
            await self.emit(db, "model.call", {
                "model": current.model, "provider": result.provider,
                "tokens_in": result.usage.get("prompt", 0),
                "tokens_out": result.usage.get("completion", 0),
                "cost_usd": result.cost_usd, "latency_ms": _latency_ms})
            return loop_react.ModelTurn(
                content=result.content or "",
                tool_calls=tuple(
                    loop_react.ToolCallRequest(
                        id=c.id, name=c.name, args=dict(c.args))
                    for c in result.tool_calls),
                # 没有真实置信度信号来源（同 Runner 自身 REACT 路径的
                # termination 接线，见 _evaluate_termination 调用处注
                # 释）——诚实传 0.0，不编造一个假信号。
                confidence=0.0, cost_usd=result.cost_usd)

        async def _tool_executor(name, args):
            call = ToolCall(id=f"paradigm-{uuid4().hex[:12]}", name=name,
                            args=args)
            return await self._execute_tool(
                db, run, tools, policy, usage, call)

        strategy = _PARADIGM_STRATEGIES[paradigm](_model_caller, _tool_executor)
        context = AssembledContext(
            messages=tuple(history), included_memory_ids=(),
            dropped_memory_ids=(), token_estimate=0, truncated=False)
        result = await strategy.run(context=context, tools=schemas)
        await self.emit(db, "loop.paradigm_selected",
                        {"paradigm": paradigm.value})
        return result.final_content

    async def run_agent_turns(
            self, *, model: str, history: list, schemas: list,
            tenant_token: str, router, usage, max_turns: int,
            check_quota, execute_serial, execute_parallel=None,
            parallel_enabled: bool = False,
            parallel_whitelist: frozenset = frozenset(),
            requires_approval=lambda name: False,
            termination_enabled: bool = False,
            max_cost_usd_setting: float = 0.0,
            on_terminated=None, shadow_hook=None) -> str:
        """Runner 驱动的通用"工具调用决策循环"骨架（批次F 收口任务一，
        F-17 那堵墙的拆除点）：模型调用 -> 无 tool_calls 则收尾 -> 有则按
        并行/串行判定分发执行 -> 每轮工具处理完检查终止策略。

        这是 ``WorkflowEngine._run_agent_unified``（旗标
        WORKFLOW_AGENT_NODE_UNIFIED_RUNNER 开启时）与 Runner 自身
        ``_agent_loop`` 的 REACT 分支共享的循环形状——并行判定
        （``_parallel_eligible``）与终止判定（``_evaluate_termination``）
        字面上是同一份函数、同一次调用，不是两份分别维护、容易漂移的拷
        贝（"第三套循环"教训的收口，见 agent_loop_common.py 顶部说明）。

        为什么不是"把 workflow 整个接到 Run 领域模型上"（F-17/F-22 判定
        过的更深路线）：``execute_serial``/``execute_parallel``（工具真正
        怎么被执行，含 guardrail/审批/Critic 判定链）与 ``on_terminated``/
        ``shadow_hook``（终止/影子评测的落地方式，含事件怎么 emit）仍然
        由调用方注入——workflow 侧传入的是 ``WorkflowEngine`` 自己已有的
        ``_execute_tool``/``_execute_tools_parallel_unified``/``_emit``，
        不是 Runner 的同名方法。原因是 Runner 那几个方法内部会调用
        ``run_statemachine.transition(db, self.run_id, ...)`` 操作
        ``Run`` 表的状态机、``self.emit`` 有自己独立的 ``seq`` 计数器——
        直接复用会拿 workflow 的 ``run_id``（一个 ``WorkflowRun.id``）去
        查/改 ``Run`` 表（查不到对应行，语义错误），或让两条独立的 seq
        计数器同时往同一个 ``run_id`` 的事件流里写 seq，产生重复序号。
        这正是 F-17 精读结论"Run 模型耦合"那堵墙在工具执行这一层依然存
        在的部分——本次收口拆掉的是"循环骨架必须各自重新实现一份"这堵
        墙，工具执行的 leaf 操作因为线粒度更细的原因仍然保持域各自实
        现，诚实记在这里，不是遗留疏漏。

        ``workflow 侧不再要求独占 session/自行 commit``（任务描述原话）
        在这个设计里是结构性满足的：本方法自身不做任何 db 读写/commit——
        全部 db 触碰都发生在调用方注入的 hook 内部（``execute_serial``
        等），而那些 hook 本来就已经在用调用方自己正确的并发纪律
        （``WorkflowEngine._db_lock``）。这比"传一个 SessionDiscipline 对
        象、内部按它 lock/commit"更彻底——本方法根本不需要知道 session
        怎么被保护，因为它压根不摸 session。调用方（见
        ``WorkflowEngine._run_agent_unified``）仍然会构造一个带正确
        ``SessionDiscipline``（lock_factory 指向自己的 ``_db_lock``、
        commit_fn 是 no-op）的 ``Runner`` 实例来调这个方法——这是"Runner
        循环真正在驱动"这句话的字面落地，也让这个 Runner 实例未来若要用
        到会碰 db 的其它 Runner 能力时，纪律已经是对的，不用另外接线。
        """
        for turn in range(max_turns):
            if not await check_quota():
                raise GuardrailBlocked("monthly model token quota exceeded")
            result = await router.chat(model, history, schemas,
                                       tenant_id=self.tenant_id,
                                       tenant_token=tenant_token)
            usage.add_tokens(result.usage, model=model,
                             provider=result.provider,
                             cost_usd=result.cost_usd)
            if not result.tool_calls:
                if shadow_hook is not None:
                    await shadow_hook(history=list(history),
                                      schemas=list(schemas))
                return result.content
            history.append(result.as_message())
            calls = result.tool_calls
            if execute_parallel is not None and _parallel_eligible(
                    calls, enabled=parallel_enabled,
                    whitelist=parallel_whitelist,
                    requires_approval=requires_approval):
                outputs = await execute_parallel(calls)
                for call, output in zip(calls, outputs):
                    history.append({"role": "tool", "tool_call_id": call.id,
                                    "content": output})
            else:
                for call in calls:
                    output = await execute_serial(call)
                    history.append({"role": "tool", "tool_call_id": call.id,
                                    "content": output})
            if termination_enabled:
                decision = _evaluate_termination(
                    turn=turn, cost_usd_spent=usage.cost_usd,
                    max_turns=max_turns,
                    max_cost_usd_setting=max_cost_usd_setting)
                if decision.should_stop:
                    if on_terminated is not None:
                        await on_terminated(reason=decision.reason,
                                            turn=turn, cost_usd=usage.cost_usd)
                    return result.content
        raise TimeoutError(
            f"agent turn loop exceeded max_turns={max_turns}")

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

    async def _save_pending_tool_batch(
            self, db, batch, *, current_agent, turn, history,
            usage_partial=None, completed_call_id=None, result=None,
            evidence=None, commit=True):
        """Persist one detached batch snapshot before publishing it in memory.

        When a call completes, its result and matching evidence are added to the
        same checkpoint snapshot that advances the cursor. The live Runner field
        is published only after the owning transaction commits. A caller may also
        pass a batch whose current call is ``waiting`` immediately before a future
        state transition; this helper intentionally performs no Run state
        transition or delegation itself.
        """
        if commit and not self._discipline.commits_transaction:
            raise RuntimeError(
                "shared session requires explicit external commit and publication"
            )

        candidate = normalize_pending_tool_batch(batch)
        if (candidate is not None
                and (isinstance(turn, bool) or not isinstance(turn, int)
                     or candidate["turn"] != turn)):
            raise ValueError("batch turn must match checkpoint turn")
        completed_receipt = None
        checkpoint_history = history
        if completed_call_id is not None:
            if candidate is None:
                raise ValueError("cannot complete a call without a pending tool batch")
            current_call = candidate["calls"][candidate["cursor"]]
            if current_call["id"] != completed_call_id:
                raise ValueError("completed call must match the pending batch cursor")
            if result is None:
                raise ValueError("completed call result must not be null")
            additions = [] if evidence is None else evidence
            if not isinstance(additions, list):
                raise ValueError("completed call evidence must be an array")
            for entry in additions:
                if not isinstance(entry, dict) or entry.get("tool_call_id") != completed_call_id:
                    raise ValueError("completed call evidence must match the completed call")

            current_call["state"] = "completed"
            current_call["result"] = result
            candidate["evidence"].extend(additions)
            next_cursor = candidate["cursor"] + 1
            candidate["cursor"] = next_cursor
            if next_cursor == len(candidate["calls"]):
                completed_batch = normalize_pending_tool_batch(
                    candidate, _allow_completed=True,
                )
                final_result = completed_batch["calls"][-1]["result"]
                if final_result.get("role") != "tool":
                    raise ValueError(
                        "final completed call result must be a tool message"
                    )
                if not isinstance(history, list):
                    raise ValueError("checkpoint history must be an array")
                checkpoint_history = []
                result_already_recorded = False
                for message in history:
                    if (isinstance(message, dict)
                            and message.get("role") == "tool"
                            and message.get("tool_call_id") == completed_call_id):
                        if message != final_result:
                            raise ValueError(
                                "checkpoint history has a conflicting tool result"
                            )
                        if result_already_recorded:
                            continue
                        result_already_recorded = True
                    checkpoint_history.append(message)
                if not result_already_recorded:
                    checkpoint_history.append(final_result)
                completed_receipt = normalize_completed_tool_batch_receipt({
                    "schema_version": 1,
                    "batch": completed_batch,
                })
                candidate = None
            else:
                candidate = normalize_pending_tool_batch(candidate)
        elif result is not None or evidence is not None:
            raise ValueError("result/evidence require completed_call_id")

        async def persist_candidate():
            checkpoint = await StateService.checkpoint(
                db, self.tenant_id, self.run_id,
                current_agent=current_agent, turn=turn,
                history=checkpoint_history,
                pending_tool_call=self._pending_approval,
                pending_tool_batch=candidate,
                completed_tool_batch_receipt=completed_receipt,
                seq=self.seq, usage_partial=usage_partial or {},
                tool_results=self._tool_results, commit=False,
            )
            return {
                "schema_version": 1,
                "checkpoint_version": checkpoint.version,
                "pending_tool_batch": normalize_pending_tool_batch(candidate),
                "completed_tool_batch_receipt": (
                    normalize_completed_tool_batch_receipt(completed_receipt)
                ),
            }

        if not commit:
            return await persist_candidate()

        async with self._discipline.lock():
            publication = await persist_candidate()
            await self._commit(db)
            self._publish_pending_tool_batch(publication)
        return publication

    def _publish_checkpoint_version(self, checkpoint_version: int) -> None:
        if (isinstance(checkpoint_version, bool)
                or not isinstance(checkpoint_version, int)
                or checkpoint_version < 0):
            raise ValueError("checkpoint publication version is invalid")
        if checkpoint_version < self._checkpoint_version:
            raise StaleCheckpoint(
                f"checkpoint publication version {checkpoint_version} is stale"
            )
        self._checkpoint_version = checkpoint_version

    def _publish_pending_tool_batch(self, publication: dict) -> None:
        """Publish a detached checkpoint candidate only after its commit."""
        if not isinstance(publication, dict):
            raise ValueError("pending tool batch publication must be an object")
        expected_fields = {
            "schema_version", "checkpoint_version", "pending_tool_batch",
            "completed_tool_batch_receipt",
        }
        if set(publication) != expected_fields:
            raise ValueError("pending tool batch publication fields are invalid")
        if (isinstance(publication["schema_version"], bool)
                or not isinstance(publication["schema_version"], int)
                or publication["schema_version"] != 1):
            raise ValueError("pending tool batch publication schema must be integer 1")
        checkpoint_version = publication["checkpoint_version"]
        if (isinstance(checkpoint_version, bool)
                or not isinstance(checkpoint_version, int)
                or checkpoint_version < 1):
            raise ValueError("pending tool batch publication version is invalid")
        pending = normalize_pending_tool_batch(
            publication["pending_tool_batch"]
        )
        receipt = normalize_completed_tool_batch_receipt(
            publication["completed_tool_batch_receipt"]
        )
        if pending is not None and receipt is not None:
            raise ValueError("publication cannot contain pending and completed batches")
        if checkpoint_version < self._checkpoint_version:
            raise StaleCheckpoint(
                f"checkpoint publication version {checkpoint_version} is stale"
            )
        if checkpoint_version == self._checkpoint_version:
            if (pending != self._pending_tool_batch
                    or receipt != self._completed_tool_batch_receipt):
                raise ValueError("conflicting checkpoint publication")
            return
        self._pending_tool_batch = pending
        self._completed_tool_batch_receipt = receipt
        self._checkpoint_version = checkpoint_version

    async def _do_pause(self, db, run, current, turn, history, *, paused_from, reason, usage):
        cp = Checkpoint(run_id=self.run_id, tenant_id=self.tenant_id, data={
            "messages": history, "history": history,
            "current_agent": current.name, "iteration": turn, "turn": turn,
            "seq": self.seq, "usage_partial": usage.snapshot(),
            "pending_approval": self._pending_approval, "paused_from": paused_from,
            "tool_results": self._tool_results,
            "pending_tool_batch": self._pending_tool_batch,
            "completed_tool_batch_receipt": self._completed_tool_batch_receipt,
        })
        async with self._discipline.lock():
            existing = await load_checkpoint(db, self.run_id)
            if existing:
                cp.version = existing.version
            checkpoint = await save_checkpoint(db, cp, commit=False)
            try:
                await transition(db, self.run_id, paused_from, "paused", reason=reason, commit=False)
            except StaleTransition:
                refreshed = await db.get(Run, self.run_id)
                if refreshed and refreshed.status.value in TERMINAL:
                    return
                raise
            await self.emit(db, "run.paused", {"reason": reason, "paused_from": paused_from,
                                               "iteration": turn})
            await self._commit(db)
            self._publish_checkpoint_version(checkpoint.version)
        log.info("run %s paused at iteration %d (%s)", self.run_id, turn, reason)

    async def _restore_from_checkpoint(self, db, run, agents, usage):
        cp = await load_checkpoint(db, self.run_id)
        if cp is None:
            return None
        self._publish_checkpoint_version(cp.version)
        d = cp.data
        history = d.get("messages") or d.get("history") or []
        turn = d.get("iteration", d.get("turn", 0))
        checkpoint_seq = d.get("seq", 0)
        if (isinstance(checkpoint_seq, bool)
                or not isinstance(checkpoint_seq, int)
                or checkpoint_seq < 0):
            checkpoint_seq = 0
        # A checkpoint can precede committed lifecycle events (for example the
        # delegation waiting event).  Restoring must never move the allocator
        # behind the database maximum or the next emit can reuse an existing
        # ``(run_id, seq)`` pair.
        self.seq = max(self.seq, checkpoint_seq)
        agent_name = d.get("current_agent", agents.default_name)
        current = self._select_agent(agents, run, agent_name)
        partial = d.get("usage_partial") or {}
        if partial:
            usage.restore(partial)
        self._pending_approval = d.get("pending_approval")
        self._pending_tool_batch = normalize_pending_tool_batch(
            d.get("pending_tool_batch")
        )
        self._completed_tool_batch_receipt = (
            normalize_completed_tool_batch_receipt(
                d.get("completed_tool_batch_receipt")
            )
        )
        self._tool_results = dict(d.get("tool_results") or {})
        await self.emit(db, "run.resumed", {"iteration": turn})
        return current, turn, history

    @staticmethod
    def _history_has_tool_result(history: list, tool_call_id: str) -> bool:
        for msg in history:
            if msg.get("role") == "tool" and msg.get("tool_call_id") == tool_call_id:
                return True
        return False

    @staticmethod
    def _pending_batch_evidence(
            *, tool_call_id: str, kind: str,
            record: ToolCallEvidence,
            collector: _TurnEvidenceCollector,
            **metadata) -> dict:
        entry = {
            "tool_call_id": tool_call_id,
            "kind": kind,
            "record": record.to_dict(),
            "critic_ran": collector.critic_ran,
            "critic_objection": (
                collector.critic_objection.to_dict()
                if collector.critic_objection is not None else None
            ),
        }
        entry.update(metadata)
        return entry

    @staticmethod
    def _restore_batch_evidence(batch: dict) -> _TurnEvidenceCollector:
        collector = _TurnEvidenceCollector()
        for entry in batch["evidence"]:
            record = entry.get("record")
            if not isinstance(record, dict):
                continue
            collector.tool_calls.append(ToolCallEvidence.from_dict(record))
            if entry.get("critic_ran") is True:
                collector.critic_ran = True
            objection = entry.get("critic_objection")
            if (collector.critic_objection is None
                    and isinstance(objection, dict)):
                collector.critic_objection = CriticObjection.from_dict(
                    objection)
        return collector

    async def _emit_retrieval_result(self, db, call, output: str, *,
                                     cached: bool) -> None:
        """3A5-1a：紧随 memory_search 的 ``tool.result`` 发一条
        ``retrieval.result``——两个调用点（缓存命中 / 真实执行）共用同一份
        解析+落事件逻辑，避免各自维护一份容易漂移。解析不出真实检索结果
        （形状不对，比如工具被拦截时的 ``{"error": ...}``）时不 emit，见
        ``_parse_retrieval_result`` 文档字符串。"""
        retrieval = _parse_retrieval_result(output)
        if retrieval is None:
            return
        await self.emit(db, "retrieval.result", {
            "tool_call_id": call.id,
            "query": call.args.get("query", ""),
            "scope": call.args.get("scope"),
            "cached": cached,
            **retrieval,
        })

    def _declare_tool_effects(self, tools, name: str) -> tuple[str, ...]:
        """Copy effect declarations from either registry implementation.

        The deprecated runtime registry has no effect metadata; the unified
        registry adapter exposes ``spec.effect_signals``.  In the former case
        this returns an empty tuple explicitly instead of accepting a caller
        supplied declaration.
        """
        registered = getattr(tools, "tools", {}).get(name)
        if registered is None:
            registered = getattr(tools, "_by_legacy_name", {}).get(name)
        spec = getattr(registered, "spec", None)
        signals = getattr(spec, "effect_signals", ())
        declared = tuple(str(signal) for signal in signals if str(signal))
        self.run_context.effect_signals.declare(name, declared)
        return declared

    def _observe_tool_effects(self, tool: str, signals: tuple[str, ...],
                              output: str) -> list[dict]:
        """Record only effects actually present in a structured tool result.

        A declaration says what *may* change; it is not an observation.  The
        previous implementation marked every declared signal observed even
        when the tool returned an unrelated string/dict, creating false
        attribution evidence.  Missing values are therefore omitted and can
        be diagnosed from the declaration/event without being counted as an
        observation.
        """
        if not signals:
            return []
        try:
            parsed = json.loads(output)
        except (TypeError, ValueError):
            parsed = output
        observed = []
        for signal in signals:
            found = False
            value = None
            if isinstance(parsed, dict):
                if signal in parsed:
                    value, found = parsed[signal], True
                else:
                    short_name = signal.rsplit(".", 1)[-1]
                    if short_name in parsed:
                        value, found = parsed[short_name], True
                    else:
                        effects = parsed.get("effect_signals")
                        if isinstance(effects, dict) and signal in effects:
                            value, found = effects[signal], True
            if not found:
                continue
            self.run_context.effect_signals.observe(
                EffectSignal(name=signal, tool=tool, value=value, observed=True,
                             observed_at=datetime.utcnow().isoformat() + "Z"))
            observed.append({"name": signal, "value": value, "observed": True})
        return observed

    async def _execute_tool(self, db, run, tools, policy, usage, call, *,
                            evidence: "_TurnEvidenceCollector | None" = None) -> str:
        """``evidence``（默认 ``None``）：批次F wave-7 任务R 接线点——不为
        None 时把这次调用的完整证据（含审批状态）追加进去。``None`` 时
        （比如 ``_run_sub_agent`` 调用本方法处理子agent 自己的工具调用）
        整段证据收集逻辑跳过，不做任何多余工作，行为与接线前完全一致。
        """
        effect_signals = self._declare_tool_effects(tools, call.name)
        event_context = self._event_context()
        if call.id in self._tool_results:
            output = self._tool_results[call.id]
            effects = self._observe_tool_effects(call.name, effect_signals, output)
            await self.emit(db, "tool.result", {
                "id": call.id, "name": call.name, "output": output[:4000], "cached": True,
                "effect_signals": list(effect_signals),
                "effect_observations": effects, **event_context,
            })
            if call.name in _RETRIEVAL_TOOL_NAMES:
                await self._emit_retrieval_result(db, call, output, cached=True)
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
        await self.emit(db, "tool.call", {"id": call.id, "name": call.name,
                                           "args": call.args,
                                           "effect_signals": list(effect_signals),
                                           **event_context})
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
                          workspace_id=self.workspace_id, user_id=run.user_id,
                          application_id=self.application_id)
        with tracer.start_as_current_span(f"tool.{call.name}"):
            output = await tools.execute(ctx, call)
        self._tool_results[call.id] = output
        effects = self._observe_tool_effects(call.name, effect_signals, output)
        usage.add_tool_call(call.name)
        await self.emit(db, "tool.result", {"id": call.id, "name": call.name,
                                            "output": output[:4000],
                                            "effect_signals": list(effect_signals),
                                            "effect_observations": effects,
                                            **event_context})
        if call.name in _RETRIEVAL_TOOL_NAMES:
            await self._emit_retrieval_result(db, call, output, cached=False)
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

        模型调用/响应解析由 ``agent.engine.loop.critic`` 提供的纯函数负责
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
        effect_map: dict[str, tuple[str, ...]] = {}
        for call in calls:
            effect_map[call.id] = self._declare_tool_effects(tools, call.name)
            if call.id in self._tool_results:
                output = self._tool_results[call.id]
                effects = self._observe_tool_effects(
                    call.name, effect_map[call.id], output)
                await self.emit(db, "tool.result", {
                    "id": call.id, "name": call.name, "output": output[:4000], "cached": True,
                    "effect_signals": list(effect_map[call.id]),
                    "effect_observations": effects,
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
                              workspace_id=self.workspace_id, user_id=run.user_id,
                              application_id=self.application_id)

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
                effects = self._observe_tool_effects(
                    call.name, effect_map[call.id], output)
                await self.emit(db, "tool.result", {"id": call.id, "name": call.name,
                                                    "output": output[:4000],
                                                    "effect_signals": list(effect_map[call.id]),
                                                    "effect_observations": effects,
                                                    **self._event_context()})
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
            await self._commit(db)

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
            await self._commit(db)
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
            _started = time.monotonic()
            result = await router.chat(agent.model, sub_history,
                                       tools.schemas(only=agent.tool_names),
                                       tenant_id=self.tenant_id,
                                       tenant_token=tenant_token)
            _latency_ms = int((time.monotonic() - _started) * 1000)
            usage.add_tokens(result.usage, model=agent.model,
                             provider=result.provider, cost_usd=result.cost_usd)
            # 3A5-1a：子agent 调用同样是一次真实模型调用，同一口径落
            # model.call（见 _agent_loop 主循环同一注释）。
            await self.emit(db, "model.call", {
                "model": agent.model, "provider": result.provider,
                "tokens_in": result.usage.get("prompt", 0),
                "tokens_out": result.usage.get("completion", 0),
                "cost_usd": result.cost_usd, "latency_ms": _latency_ms})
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
        if self._is_delegation(run):
            await self._finish_delegation(
                db, run, status="completed", content=str(content or ""),
                error_code="", error_message="", usage=usage)
            return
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
            await self._commit(db)

    async def _fail(self, db, run, reason, usage):
        if self._is_delegation(run):
            await self._finish_delegation(
                db, run, status="failed", content="",
                error_code="delegation_failed",
                error_message="delegated agent failed", usage=usage)
            return
        async with self._discipline.lock():
            try:
                await transition(db, self.run_id, run.status.value, "failed",
                                 reason=reason[:200], extra={"error": reason[:2000]},
                                 commit=False)
            except StaleTransition:
                run.status, run.error = RunStatus.failed, reason[:2000]
            await self.emit(db, "run.failed", {"reason": reason, "usage": usage.snapshot()})
            await self._commit(db)

    async def _finish_delegation_cancelled(self, db, run, usage) -> None:
        await self._finish_delegation(
            db, run, status="cancelled", content="",
            error_code="delegation_cancelled",
            error_message="delegated agent cancelled", usage=usage)

    async def _finish_delegation(
            self, db, run, *, status: str, content: str,
            error_code: str, error_message: str, usage) -> None:
        try:
            await self._finish_delegation_transaction(
                db, run, status=status, content=content,
                error_code=error_code, error_message=error_message,
                usage=usage)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(db.rollback())
            finally:
                raise
        except Exception:
            await db.rollback()
            raise

    async def _finish_delegation_transaction(
            self, db, run, *, status: str, content: str,
            error_code: str, error_message: str, usage) -> None:
        if status not in {"completed", "failed", "cancelled"}:
            raise ValueError("delegation terminal status is invalid")
        output = {
            "schema_version": 1,
            "status": status,
            "content": str(content or ""),
            "error": ({
                "code": str(error_code or "")[:128],
                "message": str(error_message or "")[:1000],
            } if status != "completed" else {}),
        }
        async with self._discipline.lock():
            query = select(Run).where(
                Run.id == self.run_id,
                Run.tenant_id == self.tenant_id,
            )
            if db.get_bind().dialect.name == "postgresql":
                query = query.with_for_update()
            locked = await db.scalar(query)
            if locked is None or not self._is_delegation(locked):
                raise ValueError("delegation child run is missing")
            if locked.output_payload:
                if (locked.output_payload == output
                        and locked.status.value == status):
                    return
                raise ValueError("delegation terminal output is immutable")
            if locked.status.value in TERMINAL:
                raise ValueError("delegation terminal output is immutable")
            try:
                await transition(
                    db, locked.id, locked.status.value, status,
                    reason=("done" if status == "completed"
                            else error_message),
                    extra=({"error": error_message}
                           if status != "completed" else None),
                    commit=False,
                )
            except StaleTransition as exc:
                raise ValueError(
                    "delegation terminal output is immutable") from exc
            locked.output_payload = output
            await db.flush()
            settled = await ExecutionWaitService.settle_run_child(
                db, child_run=locked)
            event_type = {
                "completed": "run.completed",
                "failed": "run.failed",
                "cancelled": "run.cancelled",
            }[status]
            await self.emit(db, event_type, {
                "delegation": True,
                "status": status,
                "usage": usage.snapshot(),
            })
            await self.emit(db, "agent.delegation.result", {
                "child_run_id": locked.id,
                "status": status,
                "settled_waits": settled,
            })
            await self._commit(db)

    async def _build_history(self, db, run, agent, *, tools=None) -> list:
        if self._is_delegation(run):
            payload = self._delegation_input(run)
            return [
                {"role": "system", "content": agent.instructions},
                {"role": "user", "content": payload["question"]},
            ]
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
        # Summary is durable session context; individual memories are passed as
        # typed material so the selected strategy can rank/crop them and leave
        # an auditable included/dropped record.  The default strategy retains
        # all content that fits and therefore preserves the old prompt path.
        if summary and summary.summary:
            system += "\n\n## Session Summary\n" + summary.summary
        context_memories = tuple(
            ContextMemoryItem(
                id=str(memory.id),
                content=(f"[{memory.scope}/{memory.kind}] "
                         f"{memory.title}: {memory.content}"),
                confidence=float(memory.confidence or 0.0),
                pinned=bool(memory.pinned),
                recency_rank=index,
            )
            for index, memory in enumerate(memories)
        )
        # SemanticaContextStrategy (if injected) prefetches semantic decision
        # precedents here — duck-typed: DefaultContextStrategy has no
        # ``prefetch`` attribute, so this is a no-op for the default path.
        if hasattr(self._context_strategy, 'prefetch'):
            await self._context_strategy.prefetch(db, query)
        assembled = self._context_strategy.assemble(
            ContextMaterial(system_prompt=system,
                            memory_items=context_memories,
                            tool_schemas=tuple(
                                tools.schemas(only=agent.tool_names)
                                if tools is not None else ())),
            ContextBudget(max_tokens=self._context_budget_tokens),
        )
        self._loop_ctx["assembled_context"] = assembled
        # Phase 4: emit a retrieval.result event for assemble-time Semantica
        # retrieval so the RAG governance seam can observe/audit strategy-swap
        # evidence.  Payload must match _RUNNER_RETRIEVAL_FIELDS exactly (7 keys).
        sem_items = getattr(self._context_strategy, '_semantic_items', ())
        if sem_items:
            await self.emit(db, "retrieval.result", {
                "tool_call_id": f"semantica:{self.run_id}:{self.seq}",
                "query": query,
                "scope": {"tenant_id": self.tenant_id,
                          "source": "semantica"},
                "cached": False,
                "count": len(sem_items),
                "memory_ids": [m.id for m in sem_items],
                "scores": [m.confidence for m in sem_items],
            })
        return [assembled.messages[0]] + msgs
