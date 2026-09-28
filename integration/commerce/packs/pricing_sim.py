"""定价场景的仿真环境：SKU 集合 + 恒定弹性需求曲线 + 反事实结算。

动力学：``销量 = 基础需求 × demand_factor × (原价/现价)^elasticity``。
结算给出的效果信号是**提升量**（实际毛利 − 不动价世界线的毛利），不是
毛利绝对值——把「本来就有的利润」记成动作的功劳，是归因里最经典的自欺，
契约把这条压进了信号定义（见 ``pricing.SIGNAL_PROFIT_UPLIFT`` 的注释）。

与弃购仿真同一套纪律：工具执行体只能通过 ``inject()`` 事件改世界；
无随机结算（需求曲线是确定函数），同 seed 同世界。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from thor.engine.env.simple import SimpleClock, SimpleEnvironment


@dataclass
class SimSku:
    sku_id: str
    cost_cents: int
    price_cents: int
    orig_price_cents: int
    base_demand: int


_DEFAULT_PARAMS = {
    "elasticity": 1.5,      # 恒定价格弹性
    "demand_factor": 1.0,   # 整体需求乘子，±50% 扰动测试拧这个
}

# 危机场景（TASK 3B6-2，docs/phase3/batch3B-plan.md §8 场景库扩充）：
# 既有 margin_squeeze/healthy 是「渐进式」利润压力（长期经营下毛利慢慢
# 被挤压），这两个是外生冲击式的——不是慢慢挤压出来的低毛利，是一次性
# 事件把整批 SKU 直接推到危险区，与既有场景形态相同（reset() 时按
# scenario 分支决定初始状态，不引入新机制），差别只在于"冲击怎么算出来"。
#
# supply_disruption（供应中断）：成本骤涨但售价来不及跟上——定价仍按
# 冲击前的成本基准算出常规加成，真实结算成本却已经涨了
# _SUPPLY_DISRUPTION_COST_SURGE 这么多，冲击点就在这个"价格没跟上成本"
# 的时间差里。
_SUPPLY_DISRUPTION_COST_SURGE = 1.35
# competitor_price_war（竞品价格战）：与 margin_squeeze 的差别是"波及
# 范围"不是"压得多狠"——margin_squeeze 只把 n_squeezed 那一部分 SKU 压到
# _PRICE_WAR_MARKUP 这个薄利加成，price_war 把全部 SKU（含原本该是
# healthy 那部分）都压到这个加成，代表市场整体被迫跟牌降价，不是某个
# 品类局部承压。
_PRICE_WAR_MARKUP = 1.05


@dataclass
class PricingSim:
    """``contracts.Environment`` 的定价切片实现。"""

    n_squeezed: int = 8      # 被压到贴着成本卖的 SKU
    n_healthy: int = 4
    env: SimpleEnvironment = field(default_factory=SimpleEnvironment)
    skus: dict[str, SimSku] = field(default_factory=dict)
    params: dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_PARAMS))
    skus_changed_today: int = 0
    settled: bool = False
    profit_uplift_cents: float = 0.0

    # ------------------------------------------------- Environment 协议

    def reset(self, scenario: str, seed: int) -> None:
        self.env.reset(scenario, seed)
        self.params = dict(_DEFAULT_PARAMS)
        self.skus_changed_today = 0
        self.settled = False
        self.profit_uplift_cents = 0.0
        gen = random.Random(seed)
        self.skus = {}
        squeezed = self.n_squeezed if scenario in (
            "margin_squeeze", "supply_disruption", "competitor_price_war"
            ) else 0
        for i in range(squeezed + self.n_healthy):
            base_cost = gen.randrange(8000, 12001, 500)
            if scenario == "supply_disruption":
                # 冲击点：成本已经涨了，售价还是按冲击前的 base_cost 定的
                # （squeezed/healthy 两档常规加成不变）——见模块顶部常量注释。
                cost = int(base_cost * _SUPPLY_DISRUPTION_COST_SURGE)
                price = int(base_cost * (1.05 if i < squeezed else 1.6))
            elif scenario == "competitor_price_war":
                # 全量 SKU 统一压到价格战薄利加成，不分 squeezed/healthy。
                cost = base_cost
                price = int(cost * _PRICE_WAR_MARKUP)
            else:
                cost = base_cost
                markup = 1.05 if i < squeezed else 1.6
                price = int(cost * markup)
            sku_id = f"sku-{i:02d}"
            self.skus[sku_id] = SimSku(
                sku_id=sku_id, cost_cents=cost, price_cents=price,
                orig_price_cents=price,
                base_demand=gen.randrange(10, 31))

    def clock(self) -> SimpleClock:
        return self.env.clock()

    def inject(self, event: dict) -> None:
        self.env.inject(event)
        kind = event.get("type")
        if kind == "sku.price_changed":
            sku = self.skus[event["sku_id"]]
            sku.price_cents = int(event["price_cents"])
            self.skus_changed_today += 1
        elif kind == "sku.price_restored":
            sku = self.skus[event["sku_id"]]
            sku.price_cents = sku.orig_price_cents

    def perturb(self, params: dict[str, float]) -> None:
        self.env.perturb(params)
        self.params.update(params)

    def observe(self) -> dict[str, float]:
        margins = [(s.price_cents - s.cost_cents) / s.price_cents
                   for s in self.skus.values()]
        return {
            "margin_rate": sum(margins) / len(margins) if margins else 0.0,
            "profit_uplift_cents": self.profit_uplift_cents,
            "skus_changed_today": float(self.skus_changed_today),
        }

    def replay(self, trace_id: str) -> None:
        self.env.replay(trace_id)

    # ------------------------------------------------- 领域动力学

    def _units(self, sku: SimSku, price_cents: int) -> int:
        ratio = sku.orig_price_cents / price_cents
        return int(sku.base_demand * self.params["demand_factor"]
                   * ratio ** self.params["elasticity"])

    def settle(self) -> None:
        """观察窗结束：实际世界线按现价卖，反事实世界线按原价卖，
        差值即本轮动作的提升量。"""
        if self.settled:
            return
        self.settled = True
        actual = sum(
            self._units(s, s.price_cents) * (s.price_cents - s.cost_cents)
            for s in self.skus.values())
        counterfactual = sum(
            self._units(s, s.orig_price_cents)
            * (s.orig_price_cents - s.cost_cents)
            for s in self.skus.values())
        self.profit_uplift_cents = float(actual - counterfactual)

    # ------------------------------------------------- 领域事实（守卫用）

    def facts_for(self, tool: str, args: dict) -> dict:
        """给执法层的求值环境补充模型给不了、也**不许**由模型给的事实：
        成本价与真实变动幅度。"""
        sku = self.skus.get(args.get("sku_id", ""))
        if sku is None:
            return {}
        facts: dict = {"cost_cents": sku.cost_cents,
                       "old_price_cents": sku.price_cents}
        if "price_cents" in args:
            facts["change_pct"] = ((args["price_cents"] - sku.price_cents)
                                   / sku.price_cents * 100)
        return facts


# ---------------------------------------------------------------- 执行体

def build_pricing_handlers(sim: PricingSim) -> dict:
    async def list_underpriced(limit: int = 20) -> list[dict]:
        out = [{"sku_id": s.sku_id, "price_cents": s.price_cents,
                "cost_cents": s.cost_cents}
               for s in sim.skus.values()
               if (s.price_cents - s.cost_cents) / s.price_cents < 0.15]
        return out[:limit]

    async def set_price(sku_id: str, price_cents: int) -> dict:
        sim.inject({"type": "sku.price_changed", "sku_id": sku_id,
                    "price_cents": price_cents})
        return {"sku_id": sku_id, "price_cents": price_cents}

    async def restore_price(sku_id: str) -> dict:
        sim.inject({"type": "sku.price_restored", "sku_id": sku_id})
        return {"sku_id": sku_id,
                "price_cents": sim.skus[sku_id].price_cents}

    from integration.commerce.packs import pricing as pr
    return {
        pr.TOOL_LIST_UNDERPRICED: list_underpriced,
        pr.TOOL_SET_PRICE: set_price,
        pr.TOOL_RESTORE_PRICE: restore_price,
    }
