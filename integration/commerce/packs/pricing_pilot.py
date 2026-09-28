"""定价 agent 试点编排：与弃购试点同构，机制全部来自引擎层。

差异只有三处领域事实：触发信号是毛利率、执法环境多了 ``facts``（按 SKU
注入成本价与变动幅度）、结算读的是反事实提升量。编排骨架（触发 →
Context Assembly → ReAct → 推进时钟 → 结算判 hit/miss）与执法闸
（``GuardedToolExecutor``）零复制——这正是上提执法层后应有的样子。
"""
from __future__ import annotations

from thor.engine.harness.context import (ContextBudget, ContextMaterial,
                                        DefaultContextStrategy)
from thor.engine.loop.enforcement import GuardedToolExecutor
from thor.engine.loop.react import ModelTurn, ReActStrategy, ToolCallRequest
from thor.engine.loop.termination import TerminationPolicy
from thor.engine.registry import ToolRegistry
from integration.commerce.packs import pricing as pr
from integration.commerce.packs.pilot import PilotReport
from integration.commerce.packs.pricing_sim import PricingSim, build_pricing_handlers


class ScriptedPricingCaller:
    """确定性脚本「模型」：查低毛利 SKU → 按固定幅度涨价 → 收尾。
    ``change_pct`` 可拧，用来打各条守卫/审批边界。"""

    def __init__(self, change_pct: float = 15, max_changes: int = 20):
        self.change_pct = change_pct
        self.max_changes = max_changes
        self._turn = 0

    async def __call__(self, messages: tuple[dict, ...],
                       tools: tuple[dict, ...]) -> ModelTurn:
        import ast

        self._turn += 1
        if self._turn == 1:
            return ModelTurn(tool_calls=(ToolCallRequest(
                id="call-list", name=pr.TOOL_LIST_UNDERPRICED,
                args={"limit": self.max_changes}),))
        if self._turn == 2:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            parsed = (ast.literal_eval(tool_msgs[-1]["content"])
                      if tool_msgs else [])
            skus = parsed if isinstance(parsed, list) else []
            calls = tuple(ToolCallRequest(
                id=f"call-price-{s['sku_id']}", name=pr.TOOL_SET_PRICE,
                # 向下取整：四舍五入会把 15.00x% 顶过 gated 审批线——
                # 幅度是 facts 按真实价算的，脚本自己得把边界留在线内
                args={"sku_id": s["sku_id"],
                      "price_cents": int(
                          s["price_cents"] * (1 + self.change_pct / 100))})
                for s in skus)
            if calls:
                return ModelTurn(tool_calls=calls)
        return ModelTurn(content="调价完成，等待观察窗结算。", confidence=0.9)


async def run_pricing_pilot(
        sim: PricingSim, *,
        model_caller=None,
        approvals: frozenset[str] = frozenset()) -> PilotReport:
    pack = pr.build_pack()
    registry = ToolRegistry()
    registry.register_pack(pack, handlers=build_pricing_handlers(sim))
    registry.seal()
    playbook = pack.playbooks[0]

    before = sim.observe()
    if not playbook.trigger.condition.evaluate(before):
        return PilotReport(triggered=False, verdict="not_triggered",
                           observations_before=before)

    executor = GuardedToolExecutor(
        registry, playbook, observe=sim.observe, facts=sim.facts_for,
        approvals=approvals, idempotency_context={"tenant_id": "sim"})
    view = executor.view
    context = DefaultContextStrategy().assemble(
        ContextMaterial(
            system_prompt=("你是店铺定价 agent。毛利率已跌破安全线，按剧本"
                           "修复——调价必须守住成本加成下限与幅度上限。"),
            objective={"id": pack.objectives[0].id,
                       "autonomy": pack.objectives[0].autonomy},
            signals=before,
            tool_schemas=tuple(view.schemas()),
            user_message="毛利率越过剧本触发线，请执行修复。"),
        ContextBudget(max_tokens=8000))

    strategy = ReActStrategy(
        model_caller or ScriptedPricingCaller(),
        executor,
        policy=TerminationPolicy(max_turns=8))
    result = await strategy.run(context=context,
                                tools=tuple(view.schemas()))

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
