"""弃购挽回场景的店铺仿真环境 + 工具执行体。

``agent.engine.env.simple.SimpleEnvironment`` 是域无关的最小实现（它的
docstring 写明「这不是店铺仿真器……是 domain pack 的活」）；本模块就是那个
domain 侧仿真器：组合复用 SimpleEnvironment 的时钟与事件日志，在其上加
弃购挽回需要的领域动力学（挽回概率 = 基础意愿 + 折扣敏感度 + 消息提醒）。

两条对齐 ``contracts.Environment`` 协议的设计约束：

1. **工具执行体不直改状态**，全部通过 ``inject()`` 事件走「业务链路」，
   由事件处理器改车况——这是协议对 inject 的硬要求在仿真里的对应物，
   保证未来换成真实店铺 API 时，执行体形状不变。
2. **决定论**：车况生成与结算抽签各用独立的 ``random.Random(seed)``，
   结算按 cart_id 排序抽签——同一 seed 下无论 agent 以什么顺序发券，
   结果都完全一致（否则扰动测试与回归门禁都失去意义）。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from thor.engine.env.simple import SimpleClock, SimpleEnvironment


@dataclass
class AbandonedCart:
    cart_id: str
    value_cents: int
    coupon_id: str | None = None
    coupon_discount_pct: int = 0
    coupon_revoked: bool = False
    messaged: bool = False
    recovered: bool = False


_DEFAULT_PARAMS = {
    "base_propensity": 0.05,       # 无干预自然回来的概率
    "discount_sensitivity": 0.015,  # 每 1% 折扣增加的挽回概率
    "message_boost": 0.10,         # 收到挽回消息的额外概率
    "recovery_factor": 1.0,        # 整体乘子，±50% 扰动测试拧这个
}

#  elevated 卡在 v1 触发线(0.3)与 RSI 收紧一档后的新线(0.35)之间——
#  专门用来验证「应用了收紧提案后行为真的变了」
#
# demand_cliff（需求断崖，TASK 3B6-2 危机场景）：不是"更极端的
# high_abandonment"那么简单——初始弃购率确实更高，但这不是全部差别；
# 消费信心骤降时，挽回消息对购物意愿的边际拉动也会变弱（不只是"弃购的
# 人更多"，是"同样发一条消息，效果也更差了"），这才是这个场景与单纯调高
# 一个数字的本质区别，见 reset() 里对 message_boost 的额外处理。
_SCENARIO_RATE = {"high_abandonment": 0.45, "elevated": 0.32, "calm": 0.15,
                  "demand_cliff": 0.60}
_DEMAND_CLIFF_MESSAGE_BOOST_MULT = 0.5


@dataclass
class CartRecoverySim:
    """``contracts.Environment`` 的电商实现（弃购挽回切片）。"""

    n_carts: int = 20
    env: SimpleEnvironment = field(default_factory=SimpleEnvironment)
    carts: dict[str, AbandonedCart] = field(default_factory=dict)
    params: dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_PARAMS))
    coupons_issued_today: int = 0
    settled: bool = False
    _initial_rate: float = 0.0
    _settle_rng: random.Random = field(default_factory=lambda: random.Random(1))

    # ------------------------------------------------- Environment 协议

    def reset(self, scenario: str, seed: int) -> None:
        self.env.reset(scenario, seed)
        self.params = dict(_DEFAULT_PARAMS)
        if scenario == "demand_cliff":
            self.params["message_boost"] *= _DEMAND_CLIFF_MESSAGE_BOOST_MULT
        self.coupons_issued_today = 0
        self.settled = False
        self._initial_rate = _SCENARIO_RATE.get(scenario, 0.15)
        gen = random.Random(seed)
        self._settle_rng = random.Random(seed + 1)
        self.carts = {}
        for i in range(self.n_carts):
            cart_id = f"cart-{i:02d}"
            self.carts[cart_id] = AbandonedCart(
                cart_id=cart_id,
                value_cents=gen.randrange(2000, 20001, 500))

    def clock(self) -> SimpleClock:
        return self.env.clock()

    def inject(self, event: dict) -> None:
        """事件先进日志（审计），再由领域处理器改状态——工具执行体只能
        通过这里影响世界，不允许绕过事件直改 ``carts``。"""
        self.env.inject(event)
        kind = event.get("type")
        if kind == "cart.coupon_issued":
            cart = self.carts[event["cart_id"]]
            cart.coupon_id = event["coupon_id"]
            cart.coupon_discount_pct = int(event["discount_pct"])
            cart.coupon_revoked = False
            self.coupons_issued_today += 1
        elif kind == "cart.coupon_revoked":
            for cart in self.carts.values():
                if cart.coupon_id == event["coupon_id"]:
                    cart.coupon_revoked = True
        elif kind == "cart.message_sent":
            self.carts[event["cart_id"]].messaged = True

    def perturb(self, params: dict[str, float]) -> None:
        self.env.perturb(params)
        self.params.update(params)

    def observe(self) -> dict[str, float]:
        """键名 = 信号名最后一段（pilot 的表达式变量映射约定）。"""
        total = len(self.carts) or 1
        open_carts = sum(1 for c in self.carts.values() if not c.recovered)
        return {
            "abandoned_rate": self._initial_rate * open_carts / total,
            "recovered_gmv_cents": float(sum(
                c.value_cents for c in self.carts.values() if c.recovered)),
            "coupons_issued_today": float(self.coupons_issued_today),
        }

    def replay(self, trace_id: str) -> None:
        self.env.replay(trace_id)

    # ------------------------------------------------- 领域动力学

    def settle(self) -> None:
        """观察窗结束后的一次性结算。按 cart_id 排序抽签保证决定论。"""
        if self.settled:
            return
        self.settled = True
        for cart_id in sorted(self.carts):
            cart = self.carts[cart_id]
            p = self.params["base_propensity"]
            if cart.coupon_id and not cart.coupon_revoked:
                p += self.params["discount_sensitivity"] * cart.coupon_discount_pct
            if cart.messaged:
                p += self.params["message_boost"]
            p = max(0.0, min(0.95, p * self.params["recovery_factor"]))
            if self._settle_rng.random() < p:
                cart.recovered = True


# ---------------------------------------------------------------- 执行体

def build_handlers(sim: CartRecoverySim) -> dict:
    """把仿真环境包成 ``ToolRegistry`` 需要的 handler 表（按工具名索引）。
    未来接真实店铺时，替换的只是这张表——契约与编排不动。"""

    async def list_abandoned(limit: int = 10) -> list[dict]:
        out = [{"cart_id": c.cart_id, "value_cents": c.value_cents}
               for c in sim.carts.values()
               if not c.recovered and c.coupon_id is None]
        return out[:limit]

    async def coupon_issue(cart_id: str, discount_pct: int) -> dict:
        coupon_id = f"cpn-{cart_id}"
        sim.inject({"type": "cart.coupon_issued", "cart_id": cart_id,
                    "discount_pct": discount_pct, "coupon_id": coupon_id})
        return {"coupon_id": coupon_id}

    async def coupon_revoke(coupon_id: str) -> dict:
        sim.inject({"type": "cart.coupon_revoked", "coupon_id": coupon_id})
        return {"revoked": coupon_id}

    async def message_preview(cart_id: str, tone: str = "gentle") -> dict:
        # 只读：不 inject、不改任何状态（注册表 seal 时会校验 preview 工具
        # 必须 reversible + 无 effect_signals，这里的实现要配得上那个声明）
        return {"cart_id": cart_id,
                "rendered": f"[{tone}] 您的购物车还在等您，现在回来可享优惠"}

    async def message_send(cart_id: str, tone: str = "gentle") -> dict:
        sim.inject({"type": "cart.message_sent", "cart_id": cart_id,
                    "tone": tone})
        return {"sent": cart_id}

    from integration.commerce.packs import cart_recovery as cr
    return {
        cr.TOOL_LIST_ABANDONED: list_abandoned,
        cr.TOOL_COUPON_ISSUE: coupon_issue,
        cr.TOOL_COUPON_REVOKE: coupon_revoke,
        cr.TOOL_MESSAGE_PREVIEW: message_preview,
        cr.TOOL_MESSAGE_SEND: message_send,
    }
