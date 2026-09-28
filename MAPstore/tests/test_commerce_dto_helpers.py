from types import SimpleNamespace

from MAPstore.core.dto import ns
from MAPstore.services.shop_catalog.snapshots import (
    product_snapshot,
    variant_snapshot,
)


def test_commerce_ns_converts_only_dictionary_dtos():
    value = ns({"id": "x", "count": 2})
    assert value.id == "x"
    assert ns(value) is value
    assert ns(None) is None


def test_product_snapshot_preserves_commerce_catalog_dto_shape():
    product = SimpleNamespace(
        id="p1", tenant_id="t1", name="Product", description="desc",
        image_url="/p.png", price_cents=1200, currency="USD", stock=4,
        weight_g=20, zone_id="z1", active=True, waffo_product_id="w1")
    snapshot = product_snapshot(product)
    assert snapshot["id"] == "p1"
    assert snapshot["reserved_stock"] == 0
    assert snapshot["option_names"] == []
    assert snapshot["product_kind"] == "simple"
    assert snapshot["waffo_product_id"] == "w1"
    assert snapshot["compliance_required"] is False


def test_variant_snapshot_preserves_commerce_inventory_dto_shape():
    variant = SimpleNamespace(
        id="v1", tenant_id="t1", product_id="p1", sku="SKU-1",
        options={"Color": "Red"}, price_cents=1200, stock=3, weight_g=10,
        image_url="/red.png", active=True, sort_order=1)
    snapshot = variant_snapshot(variant)
    assert snapshot["id"] == "v1"
    assert snapshot["reserved_stock"] == 0
    assert snapshot["safety_stock"] == 0
    assert snapshot["options"] == {"Color": "Red"}
