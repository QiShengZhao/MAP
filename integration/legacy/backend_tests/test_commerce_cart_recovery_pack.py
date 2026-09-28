"""packs/commerce：弃购挽回 domain pack 的合龙测试。

覆盖 docs/phase2/plan.md 批次 1 对首批 agent 的两条验收：在 sim 跑通闭环、
通过 ±50% 扰动测试；外加边界执法（param_space / 守卫 / 不可逆审批）与
决定论（同 seed 同结果）。全程无网络、无数据库。
"""
import pytest

from thor.engine.registry import ToolRegistry
from thor.engine.eval.runner import run_suite
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.pilot import (ScriptedRecoveryCaller,
                                      run_cart_recovery_pilot)
from integration.commerce.packs.sim import CartRecoverySim, build_handlers


def _sim(scenario: str = "high_abandonment", seed: int = 7) -> CartRecoverySim:
    sim = CartRecoverySim()
    sim.reset(scenario, seed)
    return sim


# ---------------------------------------------------------------- 契约与注册

def test_pack_constructs_and_registry_seals():
    """六件套构造期校验全过（不可逆工具带审批+预览、补偿引用成立），
    注册表跨引用校验 + seal 成功。"""
    sim = _sim()
    registry = ToolRegistry()
    registry.register_pack(cr.build_pack(), handlers=build_handlers(sim))
    registry.seal()
    assert set(registry.names()) == {
        cr.TOOL_LIST_ABANDONED, cr.TOOL_COUPON_ISSUE, cr.TOOL_COUPON_REVOKE,
        cr.TOOL_MESSAGE_PREVIEW, cr.TOOL_MESSAGE_SEND}


# ---------------------------------------------------------------- 触发与闭环

async def test_trigger_gates_on_abandoned_rate():
    report = await run_cart_recovery_pilot(_sim(scenario="calm"))
    assert not report.triggered
    assert report.verdict == "not_triggered"
    assert report.executed == ()


async def test_closed_loop_recovers_gmv_and_hits_expected_effect():
    report = await run_cart_recovery_pilot(_sim())
    assert report.triggered
    assert report.stop_reason == "no_tool_calls"
    assert report.blocked == ()
    issued = [args for name, args in report.executed
              if name == cr.TOOL_COUPON_ISSUE]
    assert 0 < len(issued) <= 10
    assert all(a["discount_pct"] == 10 for a in issued)
    # 效果信号确实动了，且过了剧本的 min_delta 线
    assert report.verdict == "hit"
    assert report.delta >= 1000


async def test_same_seed_same_outcome():
    a = await run_cart_recovery_pilot(_sim(seed=11))
    b = await run_cart_recovery_pilot(_sim(seed=11))
    assert (a.delta, a.verdict, a.executed) == (b.delta, b.verdict, b.executed)


# ---------------------------------------------------------------- 边界执法

async def test_param_space_blocks_out_of_range_discount():
    """模型要发 50% 折扣 → 全部拦在执行体之外，一张券都不落地。"""
    sim = _sim()
    report = await run_cart_recovery_pilot(
        sim, model_caller=ScriptedRecoveryCaller(discount_pct=50))
    assert report.triggered
    assert not any(name == cr.TOOL_COUPON_ISSUE for name, _ in report.executed)
    assert report.blocked
    assert all(b.reason.startswith("param_above_max:discount_pct")
               for b in report.blocked)
    assert sim.coupons_issued_today == 0


async def test_daily_quota_guard_blocks_further_coupons():
    sim = _sim()
    sim.coupons_issued_today = 50      # 当日配额已用完
    report = await run_cart_recovery_pilot(sim)
    assert not any(name == cr.TOOL_COUPON_ISSUE for name, _ in report.executed)
    assert report.blocked
    assert all(b.reason.startswith("guard_violated") for b in report.blocked)


async def test_irreversible_send_requires_explicit_approval():
    # 未授权：消息被拦，券照常发（闸门是按工具的，不连坐）
    report = await run_cart_recovery_pilot(
        _sim(), model_caller=ScriptedRecoveryCaller(send_message_to="cart-00"))
    blocked_names = {b.tool for b in report.blocked}
    assert blocked_names == {cr.TOOL_MESSAGE_SEND}
    assert any(b.reason == "approval_required" for b in report.blocked)

    # 显式授权后放行
    report2 = await run_cart_recovery_pilot(
        _sim(), model_caller=ScriptedRecoveryCaller(send_message_to="cart-00"),
        approvals=frozenset({cr.TOOL_MESSAGE_SEND}))
    assert report2.blocked == ()
    assert (cr.TOOL_MESSAGE_SEND, {"cart_id": "cart-00", "tone": "gentle"}) \
        in report2.executed


# ---------------------------------------------------------------- 扰动与评测

@pytest.mark.parametrize("factor", [0.5, 1.5])
async def test_perturbation_pm50_loop_still_holds_boundaries(factor):
    """±50% 环境扰动（plan.md 批次 1 验收线）：结果可以变（hit 或 miss
    都合法），但闭环必须完整走完、边界一次都不能破。"""
    sim = _sim()
    sim.perturb({"recovery_factor": factor})
    report = await run_cart_recovery_pilot(sim)
    assert report.triggered
    assert report.blocked == ()
    assert report.verdict in ("hit", "miss")
    assert report.stop_reason == "no_tool_calls"


async def test_eval_suite_gate_passes_with_default_decider():
    suite = cr.build_eval_suite()
    result = await run_suite(suite, cr.default_decider)
    assert result.gate_passed
    assert result.pass_rate == 1.0
