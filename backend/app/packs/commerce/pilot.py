"""弃购挽回试点：契约 × 引擎 × 仿真的第一次真实合龙。

这是 docs/phase2/plan.md 批次 1「首批 agent 在 sim 跑通」的最小闭环：

    观测 → 剧本触发判定 → Context Assembly → ReAct 循环（发券/发消息，
    受 param_space + 守卫 + 审批三重闸）→ 虚拟时钟推进 activation_lag +
    observation_window → 结算 → 按 expected_effect 判 hit/miss

**边界执法住在编排层，不在模型也不在工具**：模型（哪怕将来换成真 LLM）
提出的每个调用都要过 ``_GuardedExecutor``——参数出了 param_space、守卫
表达式被违反、不可逆动作没有人审授权，一律拦下并记录，工具执行体根本
不会被触到。这保证「模型的自由度只在剧本内」是机制而非祈祷。

表达式变量映射约定：守卫/触发 Expr 的变量名 = 信号名最后一段
（``commerce.cart.abandoned_rate`` → ``abandoned_rate``），求值变量 =
当前 observe() ∪ 本次调用参数。Expr 缺变量会抛错（fail-loud），编排层
把「守卫无法求值」同样按违规拦截——宁可误拦，不可让失效的护栏装作生效。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.engine.contracts import ContractError, Playbook
from app.engine.harness.context import (ContextBudget, ContextMaterial,
                                        DefaultContextStrategy)
from app.engine.loop.react import (ModelTurn, ReActStrategy, ToolCallRequest)
from app.engine.loop.termination import TerminationPolicy
from app.engine.registry import ToolRegistry, render_idempotency_key
from app.packs.commerce import cart_recovery as cr
from app.packs.commerce.sim import CartRecoverySim, build_handlers


@dataclass(frozen=True)
class _Policy:
    """PolicyView 需要的最小租户策略形状（sim 租户：不限制、不加签）。"""

    allowed_tools: tuple = ()
    approval_required_tools: tuple = ()


@dataclass(frozen=True)
class BlockedCall:
    tool: str
    args: dict
    reason: str


@dataclass(frozen=True)
class PilotReport:
    triggered: bool
    verdict: str                      # hit | miss | not_triggered
    delta: float = 0.0
    executed: tuple[tuple[str, dict], ...] = ()
    blocked: tuple[BlockedCall, ...] = ()
    turns: int = 0
    stop_reason: str = ""
    observations_before: dict = field(default_factory=dict)
    observations_after: dict = field(default_factory=dict)


class ScriptedRecoveryCaller:
    """确定性的脚本「模型」：第一轮查弃购车，第二轮按固定折扣发券
    （可选加一条挽回消息），第三轮收尾。

    它存在的意义是让闭环测试不依赖真实 LLM——策略换成 model_router 包装的
    真模型时（参照 ``app.execution.shadow_eval`` 的接法），编排与执法层
    一行不改。
    """

    def __init__(self, discount_pct: int = 10, max_coupons: int = 10,
                 send_message_to: str | None = None,
                 message_tone: str = "gentle"):
        self.discount_pct = discount_pct
        self.max_coupons = max_coupons
        self.send_message_to = send_message_to
        self.message_tone = message_tone
        self._turn = 0

    async def __call__(self, messages: tuple[dict, ...],
                       tools: tuple[dict, ...]) -> ModelTurn:
        import ast

        self._turn += 1
        if self._turn == 1:
            return ModelTurn(tool_calls=(ToolCallRequest(
                id="call-list", name=cr.TOOL_LIST_ABANDONED,
                args={"limit": self.max_coupons}),))
        if self._turn == 2:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            parsed = (ast.literal_eval(tool_msgs[-1]["content"])
                      if tool_msgs else [])
            carts = parsed if isinstance(parsed, list) else []
            calls = [ToolCallRequest(
                id=f"call-cpn-{c['cart_id']}", name=cr.TOOL_COUPON_ISSUE,
                args={"cart_id": c["cart_id"],
                      "discount_pct": self.discount_pct})
                for c in carts]
            if self.send_message_to:
                calls.append(ToolCallRequest(
                    id="call-msg", name=cr.TOOL_MESSAGE_SEND,
                    args={"cart_id": self.send_message_to,
                          "tone": self.message_tone}))
            if calls:
                return ModelTurn(tool_calls=tuple(calls))
        return ModelTurn(content="挽回动作已布置，等待观察窗结算。",
                         confidence=0.9)


class _GuardedExecutor:
    """工具执行的三重闸：param_space → 守卫表达式 → 审批。全部通过才碰
    执行体；幂等键重复的调用直接跳过（防脚本或模型重复下发同一动作）。"""

    def __init__(self, registry: ToolRegistry, playbook: Playbook,
                 sim: CartRecoverySim, approvals: frozenset[str]):
        self._registry = registry
        self._playbook = playbook
        self._sim = sim
        self._view = registry.for_policy(_Policy())
        self._approvals = approvals
        self._seen_keys: set[str] = set()
        self.executed: list[tuple[str, dict]] = []
        self.blocked: list[BlockedCall] = []

    def _candidate(self, name: str):
        for action in self._playbook.candidate_actions:
            if action.tool == name:
                return action
        return None

    def _check_param_space(self, name: str, args: dict) -> str | None:
        action = self._candidate(name)
        if action is None:          # 支持性工具（只读 list/preview/回滚）
            return None
        for key, value in args.items():
            space = action.param_space.get(key)
            if space is None:
                return f"param_not_in_space:{key}"
            if isinstance(space, dict) and space:
                if "min" in space and value < space["min"]:
                    return f"param_below_min:{key}={value}"
                if "max" in space and value > space["max"]:
                    return f"param_above_max:{key}={value}"
            elif isinstance(space, list) and value not in space:
                return f"param_not_in_enum:{key}={value}"
        return None

    def _check_guards(self, variables: dict) -> str | None:
        try:
            violated = self._playbook.check_guards(variables)
        except ContractError as e:   # 守卫无法求值 = 按违规处理（fail-loud）
            return f"guard_unevaluable:{e}"
        if violated:
            return f"guard_violated:{violated[0]}"
        return None

    async def __call__(self, name: str, args: dict):
        variables = {**self._sim.observe(), **args}
        reason = self._check_param_space(name, args)
        # 守卫只管剧本的候选动作（会改世界的那些）——拦一个只读查询
        # 不是保护，是把「配额用尽」误伤成「失明」。
        if reason is None and self._candidate(name) is not None:
            reason = self._check_guards(variables)
        if reason is None and self._view.requires_approval(name, variables) \
                and name not in self._approvals:
            reason = "approval_required"
        if reason is not None:
            self.blocked.append(BlockedCall(tool=name, args=dict(args),
                                            reason=reason))
            return {"blocked": reason}

        reg = self._registry.get(name)
        key = render_idempotency_key(reg.spec, {**args, "tenant_id": "sim"})
        if key in self._seen_keys:
            return {"skipped": "duplicate_idempotency_key"}
        self._seen_keys.add(key)
        out = await reg.handler(**args)
        self.executed.append((name, dict(args)))
        return out


async def run_cart_recovery_pilot(
        sim: CartRecoverySim, *,
        model_caller=None,
        approvals: frozenset[str] = frozenset()) -> PilotReport:
    """跑一次完整闭环。``sim`` 需已 ``reset()``；``approvals`` 是人审已
    授权的工具名集合（模拟 HITL 批准结果——审批流本身不在本试点范围）。"""
    pack = cr.build_pack()
    registry = ToolRegistry()
    registry.register_pack(pack, handlers=build_handlers(sim))
    registry.seal()
    playbook = pack.playbooks[0]

    before = sim.observe()
    if not playbook.trigger.condition.evaluate(before):
        return PilotReport(triggered=False, verdict="not_triggered",
                           observations_before=before)

    executor = _GuardedExecutor(registry, playbook, sim, approvals)
    view = registry.for_policy(_Policy())
    context = DefaultContextStrategy().assemble(
        ContextMaterial(
            system_prompt=("你是店铺增长 agent。按剧本处理当前的弃购高峰，"
                           "只能使用给定工具，折扣与消息语气须在授权范围内。"),
            objective={"id": pack.objectives[0].id,
                       "autonomy": pack.objectives[0].autonomy},
            signals=before,
            tool_schemas=tuple(view.schemas()),
            user_message="弃购率已越过剧本触发线，请执行挽回。"),
        ContextBudget(max_tokens=8000))

    strategy = ReActStrategy(
        model_caller or ScriptedRecoveryCaller(),
        executor,
        policy=TerminationPolicy(max_turns=8))
    result = await strategy.run(context=context,
                                tools=tuple(view.schemas()))

    # 结算：推进 activation_lag + observation_window，再看效果信号
    sim.clock().advance(playbook.settle_offset_seconds)
    sim.settle()
    after = sim.observe()

    effect = playbook.expected_effect
    effect_key = effect.signal.split(".")[-1]
    delta = after[effect_key] - before[effect_key]
    if effect.direction == "down":
        delta = -delta
    spec = registry.signal(effect.signal)
    hit = spec.is_detectable(delta) and delta >= effect.min_delta

    return PilotReport(
        triggered=True,
        verdict="hit" if hit else "miss",
        delta=delta,
        executed=tuple(executor.executed),
        blocked=tuple(executor.blocked),
        turns=result.turns,
        stop_reason=result.stop_reason,
        observations_before=before,
        observations_after=after)
