"""危机场景库扩充（TASK 3B6-2，docs/phase3/batch3B-plan.md §8）：
``demand_cliff``（弃购挽回域）、``supply_disruption``/
``competitor_price_war``（定价域）——外生冲击式的场景，区别于既有
``margin_squeeze``/``high_abandonment`` 的渐进式压力，见各 sim 模块的
场景常量注释。

本文件只覆盖"场景本身按预期产生危机级别的初始状态、且能驱动既有剧本的
触发判定"这一层；剧本能否在危机下正确决策已由既有
``test_commerce_pricing_pack.py``/``test_commerce_cart_recovery_pack.py``
覆盖（本文件不重复跑那些用例，只加新场景专属的断言）。
"""
from integration.commerce.packs.pricing import SIGNAL_MARGIN_RATE, build_playbook as \
    build_pricing_playbook
from integration.commerce.packs.pricing_sim import PricingSim
from integration.commerce.packs.sim import CartRecoverySim


# ---------------------------------------------------------------- pricing

def test_supply_disruption_produces_more_severe_margin_than_squeeze():
    """供应中断：成本骤涨、售价没跟上——margin_rate 应显著低于既有
    margin_squeeze（且可以是负的，代表贴本卖）。"""
    squeeze = PricingSim()
    squeeze.reset("margin_squeeze", 42)
    disruption = PricingSim()
    disruption.reset("supply_disruption", 42)
    assert (disruption.observe()["margin_rate"]
           < squeeze.observe()["margin_rate"])
    assert disruption.observe()["margin_rate"] < 0


def test_competitor_price_war_squeezes_every_sku_not_just_a_subset():
    """价格战：全部 SKU（不只是既有 margin_squeeze 压的那部分）都被压到
    价格战加成——用一个不在 margin_squeeze 里被压的高编号 SKU 索引核验。"""
    price_war = PricingSim()
    price_war.reset("competitor_price_war", 42)
    squeeze = PricingSim()
    squeeze.reset("margin_squeeze", 42)
    # margin_squeeze 只压 n_squeezed(=8) 个 SKU，高编号（sku-08 起）走
    # healthy 加成；price_war 里同样编号的 SKU 也应该被压。
    high_index_sku = "sku-08"
    squeeze_margin = ((squeeze.skus[high_index_sku].price_cents
                       - squeeze.skus[high_index_sku].cost_cents)
                      / squeeze.skus[high_index_sku].price_cents)
    war_margin = ((price_war.skus[high_index_sku].price_cents
                  - price_war.skus[high_index_sku].cost_cents)
                 / price_war.skus[high_index_sku].price_cents)
    assert war_margin < squeeze_margin


def test_crisis_pricing_scenarios_trigger_the_margin_recovery_playbook():
    """两个危机场景的 margin_rate 都必须低于剧本触发线，否则"危机场景"
    这个名号名不副实——剧本压根不会被它们触发。"""
    playbook = build_pricing_playbook()
    threshold = 0.2  # margin_rate < 0.2，见 pricing.py::build_playbook
    for scenario in ("supply_disruption", "competitor_price_war"):
        sim = PricingSim()
        sim.reset(scenario, 7)
        margin_rate = sim.observe()["margin_rate"]
        assert margin_rate < threshold, (
            f"{scenario} margin_rate={margin_rate} did not clear the "
            f"{playbook.trigger.condition.source} trigger line")


# ---------------------------------------------------------------- cart_recovery

def test_demand_cliff_has_higher_abandonment_than_high_abandonment():
    cliff = CartRecoverySim()
    cliff.reset("demand_cliff", 42)
    high = CartRecoverySim()
    high.reset("high_abandonment", 42)
    assert (cliff.observe()["abandoned_rate"]
           > high.observe()["abandoned_rate"])


def test_demand_cliff_dampens_message_boost_not_just_abandonment_rate():
    """需求断崖不是单纯调高一个数字——挽回消息的边际拉动本身也变弱。"""
    cliff = CartRecoverySim()
    cliff.reset("demand_cliff", 42)
    baseline = CartRecoverySim()
    baseline.reset("high_abandonment", 42)
    assert cliff.params["message_boost"] < baseline.params["message_boost"]


def test_demand_cliff_deterministic_across_resets():
    a = CartRecoverySim()
    a.reset("demand_cliff", 99)
    b = CartRecoverySim()
    b.reset("demand_cliff", 99)
    assert a.observe() == b.observe()
    assert a.params == b.params
