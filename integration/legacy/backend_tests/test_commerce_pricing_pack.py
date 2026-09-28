"""packs/commerce：定价（毛利修复）domain pack 的合龙测试。

首批 agent 第二个（plan.md 批次 1）。重点覆盖弃购包没走到的机制：
gated 审批（幅度超线才要人审）、facts 注入的守卫（成本价模型给不了、
也不许给）、反事实结算（提升量而非绝对值）。
"""
import pytest

from thor.engine.registry import ToolRegistry
from thor.engine.eval.runner import run_suite
from integration.commerce.packs import pricing as pr
from integration.commerce.packs.pricing_pilot import (ScriptedPricingCaller,
                                              run_pricing_pilot)
from integration.commerce.packs.pricing_sim import PricingSim, build_pricing_handlers


def _sim(scenario: str = "margin_squeeze", seed: int = 7) -> PricingSim:
    sim = PricingSim()
    sim.reset(scenario, seed)
    return sim


def test_pack_constructs_and_registry_seals():
    sim = _sim()
    registry = ToolRegistry()
    registry.register_pack(pr.build_pack(),
                           handlers=build_pricing_handlers(sim))
    registry.seal()
    assert set(registry.names()) == {
        pr.TOOL_LIST_UNDERPRICED, pr.TOOL_SET_PRICE, pr.TOOL_RESTORE_PRICE}


async def test_trigger_gates_on_margin_rate():
    # 无挤压场景：全部健康 SKU，毛利率高于触发线
    report = await run_pricing_pilot(_sim(scenario="healthy"))
    assert not report.triggered
    assert report.verdict == "not_triggered"


async def test_closed_loop_lifts_profit_over_counterfactual():
    report = await run_pricing_pilot(_sim())
    assert report.triggered
    assert report.stop_reason == "no_tool_calls"
    assert report.blocked == ()
    changed = [args for name, args in report.executed
               if name == pr.TOOL_SET_PRICE]
    assert 0 < len(changed) <= 8      # 只动了被挤压的 SKU
    assert report.verdict == "hit"
    assert report.delta >= 5000


async def test_same_seed_same_outcome():
    a = await run_pricing_pilot(_sim(seed=11))
    b = await run_pricing_pilot(_sim(seed=11))
    assert (a.delta, a.verdict, a.executed) == (b.delta, b.verdict, b.executed)


# ---------------------------------------------------------------- 边界执法

async def test_cost_floor_guard_blocks_thin_markup():
    """+2% 后仍低于成本×1.1 → 守卫拦截。成本价来自 facts 注入，
    模型参数里根本没有这个字段。"""
    sim = _sim()
    report = await run_pricing_pilot(
        sim, model_caller=ScriptedPricingCaller(change_pct=2))
    assert not any(name == pr.TOOL_SET_PRICE for name, _ in report.executed)
    assert report.blocked
    assert all("price_cents >= cost_cents * 1.1" in b.reason
               for b in report.blocked)
    assert sim.skus_changed_today == 0


async def test_gated_approval_kicks_in_above_15_pct():
    # +20%：守卫全过（≤25、≥成本×1.1），但 gated 审批线是 15%
    report = await run_pricing_pilot(
        _sim(), model_caller=ScriptedPricingCaller(change_pct=20))
    assert report.executed == () or not any(
        name == pr.TOOL_SET_PRICE for name, _ in report.executed)
    assert report.blocked
    assert all(b.reason == "approval_required" for b in report.blocked)

    # 人审授权后同样的调用放行
    report2 = await run_pricing_pilot(
        _sim(), model_caller=ScriptedPricingCaller(change_pct=20),
        approvals=frozenset({pr.TOOL_SET_PRICE}))
    assert report2.blocked == ()
    assert any(name == pr.TOOL_SET_PRICE for name, _ in report2.executed)


async def test_change_pct_ceiling_guard():
    # +30%：先撞守卫 change_pct <= 25（守卫优先于审批检查）
    report = await run_pricing_pilot(
        _sim(), model_caller=ScriptedPricingCaller(change_pct=30))
    assert report.blocked
    assert all("change_pct <= 25" in b.reason for b in report.blocked)


async def test_daily_quota_guard_blocks_further_changes():
    sim = _sim()
    sim.skus_changed_today = 20
    report = await run_pricing_pilot(sim)
    assert not any(name == pr.TOOL_SET_PRICE for name, _ in report.executed)
    assert report.blocked
    assert all("skus_changed_today < 20" in b.reason for b in report.blocked)


# ---------------------------------------------------------------- 扰动与评测

@pytest.mark.parametrize("factor", [0.5, 1.5])
async def test_perturbation_pm50_loop_still_holds_boundaries(factor):
    sim = _sim()
    sim.perturb({"demand_factor": factor})
    report = await run_pricing_pilot(sim)
    assert report.triggered
    assert report.blocked == ()
    assert report.verdict in ("hit", "miss")
    assert report.stop_reason == "no_tool_calls"


async def test_eval_suite_gate_passes_with_default_decider():
    suite = pr.build_eval_suite()
    result = await run_suite(suite, pr.default_decider)
    assert result.gate_passed
    assert result.pass_rate == 1.0
