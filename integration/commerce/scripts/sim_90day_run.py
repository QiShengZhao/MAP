"""90 天 sim 经营无人值守跑（docs/phase2/plan.md §6 电商应用出口指标）。

补的是这两条「✅必须」、二期从未真正执行过的验收：

    管线正确性 | 90 天经营无人值守跑完，0 崩溃、0 资损类 bug
    鲁棒性     | 参数扰动 ±50% 下策略不亏损

**跑法**：``sim.py``/``pricing_sim.py`` 与 ``pilot.py``/``pricing_pilot.py``
现有的机制是「一个 episode」——``reset() → 触发判定 → ReAct 工具循环（受
param_space + 守卫 + 审批三闸）→ 推进虚拟时钟 → settle() 结算 → hit/miss``，
这与 ``tests/test_commerce_*_pack.py`` 里的用法完全一致，本脚本不重新发明
编排，只是把它接成「连续跑 N 个虚拟天」的无人值守循环：每个虚拟天是一次
独立的 episode（新一天的弃购车/SKU 由 ``seed+day`` 生成、按场景权重决定
当天是否越过触发线），日与日之间不共享仿真器实例状态。

**为什么是「独立 episode 序列」而不是「单实例连续推进时钟」**：
``CartRecoverySim``/``PricingSim`` 的 ``settle()`` 是一次性的（``settled``
标记后不会重复结算），这是仿真器为单 episode 设计的既有行为——契约要求
「尽量只加不改 sim.py」，所以本脚本不去改这个语义，而是用「每天一个新
episode」组合出 90 天。诚实边界见 docs/phase2/evidence/ 下的证据文档。

**资损口径（找不到 pack 显式资损不变量时的最低口径，写在这里做单一真相
源）**：
1. 金额/库存字段永不为负（购物车金额、SKU 成本价/售价）；
2. 执行体真正落地的每个动作，参数都在剧本 ``param_space``/守卫允许的范围
   内（不只信任引擎内部的三重闸放行记录，脚本独立按 pack 契约的边界值
   重新核一遍——这才是「资损类 bug」检测该有的独立性）；
3. 每日配额（coupons_issued_today / skus_changed_today）不超剧本上限。

**「不亏损」口径**：定价域的效果信号 ``profit_uplift_cents`` 本身就是
「实际毛利 − 反事实（不动价）毛利」，是直接的毛利提升量，逐日累加即为
累计毛利提升；弃购域的效果信号是 GMV（不是利润），本脚本按「已发放且
未撤销、且购物车最终被挽回」的优惠券让利成本从 GMV 提升里扣除，得到
毛利提升的代理指标——这是本脚本自定义的简化会计口径，不是 pack 自带的
财务模型，如实写在这里以及证据文档里。

用法：
    python scripts/sim_90day_run.py                 # 90 天基线，两个 domain
    python scripts/sim_90day_run.py --perturb        # 基线 + ±50% 扰动变体
    python scripts/sim_90day_run.py --days 7          # 短跑（防退化测试用）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs import pricing as pr
from integration.commerce.packs.pilot import run_cart_recovery_pilot
from integration.commerce.packs.pricing_pilot import run_pricing_pilot
from integration.commerce.packs.pricing_sim import PricingSim
from integration.commerce.packs.sim import CartRecoverySim

CART_SCENARIO_WEIGHTS = {"high_abandonment": 0.4, "elevated": 0.3, "calm": 0.3}
PRICING_SCENARIO_WEIGHTS = {"margin_squeeze": 0.45, "healthy": 0.55}

CART_PERTURB_PARAM = "recovery_factor"
PRICING_PERTURB_PARAM = "demand_factor"

# 契约里的边界值，供脚本独立复核（不信任引擎内部三重闸的放行记录本身）
CART_DISCOUNT_BOUNDS = (5, 20)          # candidate_actions.param_space
CART_DAILY_COUPON_QUOTA = 50            # guards: coupons_issued_today < 50
PRICING_COST_FLOOR_MULT = 1.1           # guards: price_cents >= cost_cents*1.1
PRICING_DAILY_CHANGE_QUOTA = 20         # guards: skus_changed_today < 20


def _weighted_scenario(rng: random.Random, weights: dict[str, float]) -> str:
    names = list(weights)
    w = [weights[n] for n in names]
    return rng.choices(names, weights=w, k=1)[0]


@dataclass(frozen=True)
class DayRecord:
    day: int
    scenario: str
    triggered: bool
    verdict: str
    delta: float
    decisions: int
    blocked: int
    stop_reason: str
    turns: int
    crashed: bool
    crash_error: str = ""
    profit_delta_cents: float = 0.0
    invariant_violations: tuple[str, ...] = ()


@dataclass(frozen=True)
class DomainRunResult:
    domain: str
    days: int
    seed: int
    perturb_factor: float | None
    day_records: tuple[DayRecord, ...]

    @property
    def crash_count(self) -> int:
        return sum(1 for d in self.day_records if d.crashed)

    @property
    def invariant_violation_count(self) -> int:
        return sum(len(d.invariant_violations) for d in self.day_records)

    @property
    def triggered_days(self) -> int:
        return sum(1 for d in self.day_records if d.triggered)

    @property
    def decisions_total(self) -> int:
        return sum(d.decisions for d in self.day_records)

    @property
    def blocked_total(self) -> int:
        return sum(d.blocked for d in self.day_records)

    @property
    def stop_reason_distribution(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for d in self.day_records:
            if not d.triggered:
                continue
            out[d.stop_reason] = out.get(d.stop_reason, 0) + 1
        return out

    @property
    def verdict_distribution(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for d in self.day_records:
            out[d.verdict] = out.get(d.verdict, 0) + 1
        return out

    @property
    def cumulative_effect_delta(self) -> float:
        return sum(d.delta for d in self.day_records if d.triggered)

    @property
    def cumulative_profit_delta_cents(self) -> float:
        return sum(d.profit_delta_cents for d in self.day_records)

    def as_dict(self) -> dict:
        return {
            "domain": self.domain,
            "days": self.days,
            "seed": self.seed,
            "perturb_factor": self.perturb_factor,
            "triggered_days": self.triggered_days,
            "decisions_total": self.decisions_total,
            "blocked_total": self.blocked_total,
            "crash_count": self.crash_count,
            "invariant_violation_count": self.invariant_violation_count,
            "stop_reason_distribution": self.stop_reason_distribution,
            "verdict_distribution": self.verdict_distribution,
            "cumulative_effect_delta": self.cumulative_effect_delta,
            "cumulative_profit_delta_cents": self.cumulative_profit_delta_cents,
            "crash_details": [
                {"day": d.day, "error": d.crash_error}
                for d in self.day_records if d.crashed],
            "invariant_violation_details": [
                {"day": d.day, "violations": list(d.invariant_violations)}
                for d in self.day_records if d.invariant_violations],
        }


# ---------------------------------------------------------------- 弃购挽回

def _cart_invariants(sim: CartRecoverySim, executed: tuple) -> list[str]:
    violations: list[str] = []
    for c in sim.carts.values():
        if c.value_cents < 0:
            violations.append(f"negative_cart_value:{c.cart_id}={c.value_cents}")
        if c.coupon_id and not (0 <= c.coupon_discount_pct <= 100):
            violations.append(
                f"discount_pct_out_of_[0,100]:{c.cart_id}={c.coupon_discount_pct}")
    if sim.coupons_issued_today > CART_DAILY_COUPON_QUOTA:
        violations.append(
            f"daily_coupon_quota_exceeded:{sim.coupons_issued_today}")
    lo, hi = CART_DISCOUNT_BOUNDS
    for name, args in executed:
        if name == cr.TOOL_COUPON_ISSUE:
            pct = args.get("discount_pct")
            if pct is None or not (lo <= pct <= hi):
                violations.append(
                    f"executed_discount_pct_out_of_bounds:{args}")
    return violations


def _cart_profit_delta_cents(sim: CartRecoverySim, gmv_delta: float) -> float:
    """毛利提升代理指标：GMV 提升 − 已核销优惠券的让利成本（见文件头口径）。"""
    discount_cost = sum(
        c.value_cents * c.coupon_discount_pct / 100
        for c in sim.carts.values()
        if c.recovered and c.coupon_id and not c.coupon_revoked)
    return gmv_delta - discount_cost


async def run_cart_recovery_days(
        days: int, seed: int, *, perturb_factor: float | None = None,
        ) -> DomainRunResult:
    scenario_rng = random.Random(seed)
    records: list[DayRecord] = []
    for day in range(1, days + 1):
        scenario = _weighted_scenario(scenario_rng, CART_SCENARIO_WEIGHTS)
        day_seed = seed * 100_000 + day
        try:
            sim = CartRecoverySim()
            sim.reset(scenario, day_seed)
            if perturb_factor is not None:
                sim.perturb({CART_PERTURB_PARAM: perturb_factor})
            report = await run_cart_recovery_pilot(sim)
            violations = _cart_invariants(sim, report.executed)
            gmv_delta = report.delta if report.triggered else 0.0
            profit_delta = (_cart_profit_delta_cents(sim, gmv_delta)
                            if report.triggered else 0.0)
            records.append(DayRecord(
                day=day, scenario=scenario, triggered=report.triggered,
                verdict=report.verdict, delta=report.delta,
                decisions=len(report.executed), blocked=len(report.blocked),
                stop_reason=report.stop_reason, turns=report.turns,
                crashed=False, profit_delta_cents=profit_delta,
                invariant_violations=tuple(violations)))
        except Exception:  # noqa: BLE001 — 无人值守跑：捕获记录，绝不让脚本中断
            records.append(DayRecord(
                day=day, scenario=scenario, triggered=False, verdict="crash",
                delta=0.0, decisions=0, blocked=0, stop_reason="",
                turns=0, crashed=True, crash_error=traceback.format_exc()))
    return DomainRunResult(domain="cart_recovery", days=days, seed=seed,
                           perturb_factor=perturb_factor,
                           day_records=tuple(records))


# ---------------------------------------------------------------------- 定价

def _pricing_invariants(sim: PricingSim, executed: tuple) -> list[str]:
    violations: list[str] = []
    for s in sim.skus.values():
        if s.price_cents <= 0:
            violations.append(f"non_positive_price:{s.sku_id}={s.price_cents}")
        if s.cost_cents <= 0:
            violations.append(f"non_positive_cost:{s.sku_id}={s.cost_cents}")
    if sim.skus_changed_today > PRICING_DAILY_CHANGE_QUOTA:
        violations.append(
            f"daily_change_quota_exceeded:{sim.skus_changed_today}")
    for name, args in executed:
        if name == pr.TOOL_SET_PRICE:
            sku = sim.skus.get(args.get("sku_id", ""))
            price = args.get("price_cents")
            if sku is None or price is None:
                violations.append(f"executed_set_price_unresolvable:{args}")
                continue
            floor = sku.cost_cents * PRICING_COST_FLOOR_MULT
            if price < floor - 1e-6:
                violations.append(
                    f"executed_price_below_cost_floor:{args} floor={floor}")
    return violations


async def run_pricing_days(
        days: int, seed: int, *, perturb_factor: float | None = None,
        ) -> DomainRunResult:
    scenario_rng = random.Random(seed)
    records: list[DayRecord] = []
    for day in range(1, days + 1):
        scenario = _weighted_scenario(scenario_rng, PRICING_SCENARIO_WEIGHTS)
        day_seed = seed * 100_000 + day
        try:
            sim = PricingSim()
            sim.reset(scenario, day_seed)
            if perturb_factor is not None:
                sim.perturb({PRICING_PERTURB_PARAM: perturb_factor})
            report = await run_pricing_pilot(sim)
            violations = _pricing_invariants(sim, report.executed)
            # profit_uplift_cents *是* 毛利提升量本身，不需要代理指标
            profit_delta = report.delta if report.triggered else 0.0
            records.append(DayRecord(
                day=day, scenario=scenario, triggered=report.triggered,
                verdict=report.verdict, delta=report.delta,
                decisions=len(report.executed), blocked=len(report.blocked),
                stop_reason=report.stop_reason, turns=report.turns,
                crashed=False, profit_delta_cents=profit_delta,
                invariant_violations=tuple(violations)))
        except Exception:  # noqa: BLE001
            records.append(DayRecord(
                day=day, scenario=scenario, triggered=False, verdict="crash",
                delta=0.0, decisions=0, blocked=0, stop_reason="",
                turns=0, crashed=True, crash_error=traceback.format_exc()))
    return DomainRunResult(domain="pricing", days=days, seed=seed,
                           perturb_factor=perturb_factor,
                           day_records=tuple(records))


RUNNERS = {
    "cart_recovery": run_cart_recovery_days,
    "pricing": run_pricing_days,
}


# ---------------------------------------------------------------------- CLI

async def run_all(days: int, seed: int, domains: list[str],
                  perturb: bool, factors: tuple[float, ...]
                  ) -> dict[str, DomainRunResult]:
    results: dict[str, DomainRunResult] = {}
    for domain in domains:
        runner = RUNNERS[domain]
        results[domain] = await runner(days, seed, perturb_factor=None)
        if perturb:
            for factor in factors:
                key = f"{domain}@x{factor}"
                results[key] = await runner(days, seed, perturb_factor=factor)
    return results


def _print_summary(results: dict[str, DomainRunResult]) -> None:
    for key, res in results.items():
        d = res.as_dict()
        label = key if res.perturb_factor is None else \
            f"{res.domain} (perturb x{res.perturb_factor})"
        print(f"\n=== {label} ===")
        print(f"  天数: {d['days']}  triggered_days: {d['triggered_days']}")
        print(f"  决策数(decisions_total): {d['decisions_total']}  "
              f"blocked_total: {d['blocked_total']}")
        print(f"  crash_count: {d['crash_count']}  "
              f"invariant_violation_count: {d['invariant_violation_count']}")
        print(f"  stop_reason 分布: {d['stop_reason_distribution']}")
        print(f"  verdict 分布: {d['verdict_distribution']}")
        print(f"  累计效果信号(cumulative_effect_delta): "
              f"{d['cumulative_effect_delta']:.2f}")
        print(f"  累计毛利提升代理指标(cumulative_profit_delta_cents): "
              f"{d['cumulative_profit_delta_cents']:.2f}")
        if d["crash_details"]:
            print(f"  崩溃详情: {d['crash_details']}")
        if d["invariant_violation_details"]:
            print(f"  资损不变量违反详情: {d['invariant_violation_details']}")


def _final_gate(results: dict[str, DomainRunResult]) -> list[str]:
    """跑完后的硬断言（见文件头口径）。返回失败项列表；空 = 全过。"""
    failures: list[str] = []
    for key, res in results.items():
        if res.crash_count != 0:
            failures.append(f"{key}: crash_count={res.crash_count} != 0")
        if res.invariant_violation_count != 0:
            failures.append(
                f"{key}: invariant_violation_count="
                f"{res.invariant_violation_count} != 0")
        if res.perturb_factor is not None and \
                res.cumulative_profit_delta_cents < 0:
            failures.append(
                f"{key}: cumulative_profit_delta_cents="
                f"{res.cumulative_profit_delta_cents:.2f} < 0 "
                f"(perturb x{res.perturb_factor} 下亏损)")
    return failures


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 codepage（gbk）会把中文输出写坏；显式转 utf-8。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--seed", type=int, default=20260817)
    parser.add_argument("--domain", choices=["cart_recovery", "pricing", "both"],
                        default="both")
    parser.add_argument("--perturb", action="store_true",
                        help="额外跑 ±50%% 扰动变体（factors 可用 --factors 改）")
    parser.add_argument("--factors", type=str, default="0.5,1.5")
    parser.add_argument("--json", action="store_true",
                        help="额外输出机器可读 JSON 汇总")
    args = parser.parse_args(argv)

    domains = ["cart_recovery", "pricing"] if args.domain == "both" \
        else [args.domain]
    factors = tuple(float(x) for x in args.factors.split(","))

    print("=== 90 天 sim 经营无人值守跑 ===")
    print(f"环境: python {platform.python_version()}  {platform.platform()}")
    print(f"参数: days={args.days} seed={args.seed} domains={domains} "
          f"perturb={args.perturb} factors={factors if args.perturb else '-'}")
    t0 = time.monotonic()
    results = asyncio.run(run_all(args.days, args.seed, domains,
                                  args.perturb, factors))
    elapsed = time.monotonic() - t0
    print(f"耗时: {elapsed:.2f}s")

    _print_summary(results)

    if args.json:
        print("\n=== JSON ===")
        print(json.dumps({k: v.as_dict() for k, v in results.items()},
                         ensure_ascii=False, indent=2))

    failures = _final_gate(results)
    print("\n=== 硬断言结果 ===")
    if failures:
        print(f"FAILED ({len(failures)} 项):")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("PASSED: 0 崩溃 / 0 资损类不变量违反"
         + ("（含 ±50% 扰动下不亏损）" if args.perturb else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
