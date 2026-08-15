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

from app.engine.env.simple import SimpleClock, SimpleEnvironment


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
        squeezed = self.n_squeezed if scenario == "margin_squeeze" else 0
        for i in range(squeezed + self.n_healthy):
            cost = gen.randrange(8000, 12001, 500)
            markup = 1.05 if i < squeezed else 1.6
            sku_id = f"sku-{i:02d}"
            price = int(cost * markup)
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

    from app.packs.commerce import pricing as pr
    return {
        pr.TOOL_LIST_UNDERPRICED: list_underpriced,
        pr.TOOL_SET_PRICE: set_price,
        pr.TOOL_RESTORE_PRICE: restore_price,
    }
