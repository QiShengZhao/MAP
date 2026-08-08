from services.shop_erp.source_adapters import get_source_adapter
from services.shop_erp.agent_tools import safe_plan
from services.shop_erp.agent_executor import execute_tool


def test_1688_adapter_normalizes_supplier_fields():
    out = get_source_adapter("1688").normalize({
        "offerId": "offer-1", "sellerId": "seller-1",
        "subject": "USB Hub", "price": "12.50",
        "skus": [{"sku": "black"}],
    })
    assert out["external_product_id"] == "offer-1"
    assert out["seller_id"] == "seller-1"
    assert out["title"] == "USB Hub"
    assert out["price_cents"] == 1250
    assert out["variants"][0]["sku"] == "black"


def test_canonical_cents_are_not_scaled_twice():
    out = get_source_adapter("alibaba").normalize({
        "productId": "p1", "title": "Cable", "price_cents": 2999,
        "supplier_cost_cents": 900,
    })
    assert out["price_cents"] == 2999
    assert out["supplier_cost_cents"] == 900


def test_agent_plan_cannot_invent_tools_or_skip_publish_approval():
    plan = safe_plan({"steps": ["drop_database", "pricing.calculate"],
                      "risk": "low"})
    assert "drop_database" not in plan["steps"]
    assert "pricing.calculate" in plan["steps"]
    assert "listing.publish" in plan["steps"]
