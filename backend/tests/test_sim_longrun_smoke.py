"""防退化短跑：``scripts/sim_90day_run.py``（90 天 sim 无人值守跑，
docs/phase2/plan.md §6「90 天经营无人值守跑完，0 崩溃、0 资损类 bug」+
「±50% 扰动下不亏损」）用 7 天短版走**同一条代码路径**，进常规套件。

不是长跑本身的替代——长跑证据在 docs/phase2/evidence/2026-08-17-sim-90day-run.md
（真实跑了 90 天，秒级完成）。这里只保证脚本代码不会被后续改动悄悄改坏：
导入得进来、每日 episode 跑得完、资损口径断言与 ``_final_gate`` 判定逻辑
仍然按预期工作。7 天足以覆盖两个 domain 的触发/未触发两条分支（场景权重
见脚本 ``CART_SCENARIO_WEIGHTS``/``PRICING_SCENARIO_WEIGHTS``），无需跑满
90 天就能验证代码路径。
"""
from scripts.sim_90day_run import (_final_gate, run_cart_recovery_days,
                                   run_pricing_days)

DAYS = 7
SEED = 20260817


async def test_cart_recovery_seven_day_smoke_clean():
    result = await run_cart_recovery_days(DAYS, SEED)
    assert result.days == DAYS
    assert result.crash_count == 0
    assert result.invariant_violation_count == 0
    assert result.decisions_total > 0      # agent 真的做了事，不是空转
    assert result.triggered_days > 0       # 场景权重下 7 天内必有触发日


async def test_pricing_seven_day_smoke_clean():
    result = await run_pricing_days(DAYS, SEED)
    assert result.days == DAYS
    assert result.crash_count == 0
    assert result.invariant_violation_count == 0
    assert result.decisions_total > 0
    assert result.triggered_days > 0


async def test_perturbation_seven_day_smoke_not_losing_money():
    """±50% 扰动下同一条路径：两个 domain × 两个因子，累计毛利不为负。"""
    for runner in (run_cart_recovery_days, run_pricing_days):
        for factor in (0.5, 1.5):
            result = await runner(DAYS, SEED, perturb_factor=factor)
            assert result.crash_count == 0
            assert result.invariant_violation_count == 0
            assert result.cumulative_profit_delta_cents >= 0


async def test_final_gate_reports_clean_run():
    """``_final_gate`` 是脚本硬断言的落地函数——防它被顺手改坏成总放行。"""
    cart = await run_cart_recovery_days(DAYS, SEED)
    pricing = await run_pricing_days(DAYS, SEED)
    failures = _final_gate({"cart_recovery": cart, "pricing": pricing})
    assert failures == []
