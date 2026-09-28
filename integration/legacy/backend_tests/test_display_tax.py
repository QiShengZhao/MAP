"""二期批次 B · B4：价税展示合规。

``TaxRule.price_includes_tax`` 一直正确驱动着**算术**（shop_tax 有 19 条单测），
但在这之前**零展示代码读它**——前台只会把 ``price_cents`` 原样渲染出去。于是
欧盟站页面上是一个含税价，却没有任何地方写着「含税」；美国站是净价，也没有
任何地方写着「税另计」。买家看到的数字对不对，取决于他自己猜对没猜对。

这一批只做一件事：**拿哪个数给用户看，以及怎么标注它**。税率算法一行不改。
"""
import pytest

from MAPstore.backend.domain import erp_models  # noqa: F401  （下单会同步 ERP 库存）
from MAPstore.backend.domain.commerce_order_models import TaxRule
from MAPstore.services.shop_common import resolve_product_pricing

from test_shop_round6 import _setup_shop

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
async def _service_mesh(client):
    """Pricing's Catalog lookup is an RPC even when the assertion is pure."""
    yield client


async def _priced(db_session, dest=None, rule: dict | None = None):
    """建一个商品（可选带税规），返回它在 ``dest`` 目的国的展示价。

    目的国与税规的 country 是两回事：前者是买家在哪，后者是规则配给哪。测「配了
    DE 的规则、但买家在 AQ」这类组合时必须分开传。
    """
    _, product = await _setup_shop(db_session)
    if rule:
        db_session.add(TaxRule(tenant_id=product.tenant_id, **rule))
        await db_session.commit()
    return await resolve_product_pricing(db_session, product, [],
                                         country=dest)


# ------------------------------------------------------------ 欧盟：含税展示
async def test_eu_price_is_shown_gross_and_labelled(db_session):
    """含税报价：标价即含税价，net 从里面倒推。

    页面上的数不变——它本来就是含税价。变的是它**终于说得清自己是什么**：
    display_mode=gross 让前端知道该挂「incl. VAT」，net/gross 拆分让发票与
    B2B 询价有据可依。
    """
    p = await _priced(db_session, "DE", {
        "country": "DE", "rate_bps": 1900, "kind": "vat",
        "price_includes_tax": True, "incoterm": "DDP"})
    assert p["display_mode"] == "gross"
    assert p["gross_cents"] == p["price_cents"], "含税报价下标价就是含税价"
    assert p["net_cents"] < p["gross_cents"], "净额没有从含税价里倒推出来"
    assert p["net_cents"] + p["tax_cents"] == p["gross_cents"]
    assert p["tax_rate_bps"] == 1900 and p["tax_included_in_price"] is True


# ------------------------------------------------------------ 美国：净价展示
async def test_us_price_is_shown_net_with_tax_on_top(db_session):
    """不含税报价：标价是净价，税在结算时加——美式习惯，展示不变。"""
    p = await _priced(db_session, "US", {
        "country": "US", "rate_bps": 700, "kind": "sales_tax",
        "price_includes_tax": False, "incoterm": "DDP"})
    assert p["display_mode"] == "net"
    assert p["net_cents"] == p["price_cents"]
    assert p["gross_cents"] > p["net_cents"], "含税额没算出来，结算页无从预告"
    assert p["tax_included_in_price"] is False


# ------------------------------------------------------------ DDU：税费到付
async def test_ddu_does_not_fold_tax_into_the_displayed_price(db_session):
    """DDU 下平台不代收，税由承运商向买家收。

    把这笔税加进展示价等于替承运商收钱——买家会以为标价就是到手价。展示仍是
    净价，但 tax_collected=False 让前端能标出「税费到付」，而不是闭口不提。
    """
    p = await _priced(db_session, "BR", {
        "country": "BR", "rate_bps": 1700, "kind": "vat",
        "price_includes_tax": False, "incoterm": "DDU"})
    assert p["display_mode"] == "net"
    assert p["tax_collected"] is False
    assert p["gross_cents"] == p["net_cents"], "把不代收的税加进了展示价"


# ------------------------------------------------------------ 无规则：回落
async def test_no_rule_falls_back_to_the_listed_price(db_session):
    """目的国没配税规：原样展示，不编一个默认税率。

    编一个默认值会让页面显示一个**没人算过的数**，而且看起来和真的一样。
    宁可什么都不声称。
    """
    p = await _priced(db_session, "AQ")
    assert p["display_mode"] == "net"
    assert p["net_cents"] == p["gross_cents"] == p["price_cents"]
    assert p["tax_rate_bps"] == 0 and p["tax_cents"] == 0


async def test_no_country_keeps_the_contract_shape(db_session):
    """不传目的国也要给全这些键——前端 pick() 是白名单式的。

    键时有时无，PriceTag 会在某些路由上拿到 undefined；那种缺陷只在
    特定页面 + 特定国家的组合下出现，最难复现。
    """
    p = await _priced(db_session)
    for key in ("net_cents", "gross_cents", "tax_cents", "tax_rate_bps",
                "display_mode", "tax_included_in_price", "tax_collected"):
        assert key in p, f"缺键 {key}"


# ------------------------------------------------------------ 契约：JSON 一致
async def test_product_json_carries_the_tax_view_in_both_branches(db_session):
    """商品 JSON 的两个分支（有/无 pricing）都要带税视图。

    ``_product_public`` 有两条 return 路径，只改一条是这个函数的经典坑：
    列表页带 country 走上面那条、不带走下面那条，前端拿到两种形状。
    """
    from MAPstore.services.shop_catalog.api import _product_public

    _, product = await _setup_shop(db_session)
    without = _product_public(product, [])
    assert without["display_mode"] == "net"
    assert without["gross_cents"] == without["price_cents"]

    db_session.add(TaxRule(tenant_id=product.tenant_id, country="DE",
                           rate_bps=1900, kind="vat",
                           price_includes_tax=True, incoterm="DDP"))
    await db_session.commit()
    pricing = await resolve_product_pricing(db_session, product, [],
                                            country="DE")
    with_tax = _product_public(product, [], pricing=pricing)
    assert with_tax["display_mode"] == "gross"
    assert with_tax["net_cents"] < with_tax["gross_cents"]
