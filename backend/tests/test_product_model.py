"""C4 商品模型：属性模板 / 属性赋值 / 捆绑 / 关系。"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.c4_product_model import (
    ProductAttribute, ProductBundleItem, ProductRelation, ShopAttributeDef)
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_catalog.product_model import (
    BundleStockError, bundle_lines_for_order, bundle_snapshot_for_order,
    create_attribute_def,
    set_bundle_items, set_product_attributes, set_product_relations)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-c4"


async def _product(db, name, category_id="cat1", stock=10,
                   product_kind="simple"):
    p = Product(tenant_id=TENANT, name=name, category_id=category_id,
                stock=stock, product_kind=product_kind)
    db.add(p)
    await db.flush()
    return p


async def test_required_attribute_blocks_assign(db_session):
    p = await _product(db_session, "toy")
    d = await create_attribute_def(
        db_session, tenant_id=TENANT, category_id="cat1", key="material",
        required=True)
    with pytest.raises(ValueError, match="required attribute missing"):
        await set_product_attributes(db_session, tenant_id=TENANT,
                                     product_id=p.id, values={})
    await set_product_attributes(db_session, tenant_id=TENANT,
                                 product_id=p.id, values={"material": "wood"})
    rows = (await db_session.scalars(select(ProductAttribute).where(
        ProductAttribute.tenant_id == TENANT))).all()
    assert len(rows) == 1
    assert d.id


async def test_unknown_attribute_is_rejected(db_session):
    p = await _product(db_session, "toy")
    with pytest.raises(ValueError, match="unknown attribute"):
        await set_product_attributes(db_session, tenant_id=TENANT,
                                     product_id=p.id, values={"nope": "x"})


async def test_bundle_lines_validate_stock(db_session):
    parent = await _product(db_session, "bundle", stock=0,
                            product_kind="bundle")
    child = await _product(db_session, "child", stock=3)
    await set_bundle_items(
        db_session, tenant_id=TENANT, product_id=parent.id,
        items=[{"child_id": child.id, "qty": 2}])
    lines = await bundle_lines_for_order(db_session, tenant_id=TENANT,
                                         product_id=parent.id, requested_qty=1)
    assert lines == [{"product_id": child.id, "qty": 2}]
    with pytest.raises(BundleStockError):
        await bundle_lines_for_order(db_session, tenant_id=TENANT,
                                     product_id=parent.id, requested_qty=2)


async def test_bundle_snapshot_captures_exact_child_sku_price_and_versions(db_session):
    from MAPstore.backend.domain.catalog_models import ProductVariant

    parent = await _product(db_session, "versioned bundle", stock=0,
                            product_kind="bundle")
    child = await _product(db_session, "variant child", stock=0)
    child.option_names = ["Size"]
    variant = ProductVariant(tenant_id=TENANT, product_id=child.id,
                             sku="CHILD-SKU-M", options={"Size": "M"},
                             price_cents=1_250, stock=10, weight_g=25)
    db_session.add(variant)
    await db_session.flush()
    await set_bundle_items(
        db_session, tenant_id=TENANT, product_id=parent.id,
        items=[{"child_id": child.id, "variant_id": variant.id, "qty": 2}])

    first = await bundle_snapshot_for_order(
        db_session, tenant_id=TENANT, product_id=parent.id, requested_qty=3)
    assert first["bundle_version"] >= 2
    assert first["composition_version"]
    assert first["lines"] == [{
        "product_id": child.id, "variant_id": variant.id,
        "sku": "CHILD-SKU-M", "qty": 6, "component_qty": 2,
        "unit_price_cents": 1_250, "currency": "USD", "weight_g": 25,
        "zone_id": "",
    }]

    await set_bundle_items(
        db_session, tenant_id=TENANT, product_id=parent.id,
        items=[{"child_id": child.id, "variant_id": variant.id, "qty": 1}])
    second = await bundle_snapshot_for_order(
        db_session, tenant_id=TENANT, product_id=parent.id, requested_qty=3)
    assert second["bundle_version"] > first["bundle_version"]
    assert second["composition_version"] != first["composition_version"]
    assert second["lines"][0]["qty"] == 3


async def test_internal_bundle_contract_exposes_snapshot_without_mutation(db_session):
    from MAPstore.services.shop_catalog.internal_api import BundleLinesIn, bundle_lines

    parent = await _product(db_session, "contract bundle", stock=0,
                            product_kind="bundle")
    child = await _product(db_session, "contract child", stock=4)
    await set_bundle_items(
        db_session, tenant_id=TENANT, product_id=parent.id,
        items=[{"child_id": child.id, "qty": 2}])
    before_stock = child.stock

    result = await bundle_lines(
        BundleLinesIn(product_id=parent.id, quantity=2, tenant_id=TENANT),
        db_session)

    assert result["bundle"]["parent_id"] == parent.id
    assert result["bundle"]["bundle_version"] == parent.bundle_version
    assert result["bundle"]["composition_version"]
    assert result["bundle"]["components"][0]["component_qty"] == 2
    assert result["lines"][0]["product_id"] == child.id
    assert result["lines"][0]["qty"] == 4
    assert result["lines"][0]["unit_price_cents"] == child.price_cents
    assert child.stock == before_stock


async def test_relations_tenant_scoped(db_session):
    a = await _product(db_session, "a")
    b = await _product(db_session, "b")
    await set_product_relations(
        db_session, tenant_id=TENANT, product_id=a.id,
        relations=[{"to_id": b.id, "kind": "accessory", "sort_order": 1}])
    own = (await db_session.scalars(select(ProductRelation).where(
        ProductRelation.tenant_id == TENANT))).all()
    other = (await db_session.scalars(select(ProductRelation).where(
        ProductRelation.tenant_id == "other"))).all()
    assert len(own) == 1
    assert own[0].kind == "accessory"
    assert other == []


async def test_attribute_def_unique_per_tenant_category_key(db_session):
    d1 = await create_attribute_def(db_session, tenant_id=TENANT,
                                    category_id="cat1", key="size")
    d2 = await create_attribute_def(db_session, tenant_id=TENANT,
                                    category_id="cat1", key="size")
    assert d1.id == d2.id
