"""packs/commerce/composite_tools.py：复合只读工具的纯函数单测（普通
套件里的常规单测，独立于 ``engine/rsi/sandbox_bridge.py`` 的沙箱化执行——
沙箱侧跑的是这份逻辑的独立副本，见
``tests/test_commerce_sandbox_bridge_round.py`` 里内嵌的候选测试源码）。
"""
from integration.commerce.packs.composite_tools import (TOOL_NAME,
                                                 check_recovery_readiness)


def test_recoverable_when_stock_available():
    carts = [{"cart_id": "cart-01", "product_id": "sku-1"}]
    report = check_recovery_readiness(carts, {"sku-1": 5})
    assert report == [{"cart_id": "cart-01", "product_id": "sku-1",
                       "available_qty": 5, "recoverable": True}]


def test_not_recoverable_when_out_of_stock():
    carts = [{"cart_id": "cart-02", "product_id": "sku-2"}]
    report = check_recovery_readiness(carts, {"sku-2": 0})
    assert report[0]["recoverable"] is False


def test_missing_inventory_record_treated_as_out_of_stock():
    """查不到库存记录不能当「有货」的默认值——宁可少发一张券。"""
    carts = [{"cart_id": "cart-03", "product_id": "sku-unknown"}]
    report = check_recovery_readiness(carts, {})
    assert report[0]["available_qty"] == 0
    assert report[0]["recoverable"] is False


def test_multiple_carts_independently_evaluated():
    carts = [{"cart_id": "cart-04", "product_id": "sku-a"},
             {"cart_id": "cart-05", "product_id": "sku-b"}]
    inventory = {"sku-a": 3, "sku-b": 0}
    report = check_recovery_readiness(carts, inventory)
    assert report[0]["recoverable"] is True
    assert report[1]["recoverable"] is False


def test_inputs_are_not_mutated():
    carts = [{"cart_id": "cart-06", "product_id": "sku-c"}]
    inventory = {"sku-c": 2}
    check_recovery_readiness(carts, inventory)
    assert carts == [{"cart_id": "cart-06", "product_id": "sku-c"}]
    assert inventory == {"sku-c": 2}


def test_tool_name_is_namespaced_under_commerce():
    assert TOOL_NAME == "commerce.cart.recovery_readiness"
