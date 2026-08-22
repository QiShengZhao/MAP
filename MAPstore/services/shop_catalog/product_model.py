"""C4 商品模型服务层：属性模板 / 属性赋值 / 捆绑 / 关系。"""
from sqlalchemy import delete, select

from MAPstore.backend.domain.c4_product_model import (
    ProductAttribute, ProductBundleItem, ProductRelation, ShopAttributeDef)
from MAPstore.backend.domain.catalog_models import Product


class BundleStockError(Exception):
    """捆绑子件库存不足。"""


ATTR_KINDS = frozenset({"text", "number", "boolean", "select"})
RELATION_KINDS = frozenset({"accessory", "substitute", "related"})


async def create_attribute_def(db, *, tenant_id: str, category_id: str,
                               key: str, label: str = "", kind: str = "text",
                               required: bool = False, options=None,
                               sort_order: int = 0, active: bool = True):
    key = (key or "").strip()
    if not key or not category_id:
        raise ValueError("attribute def needs category_id and key")
    if kind not in ATTR_KINDS:
        raise ValueError(f"unknown attribute kind: {kind}")
    existing = await db.scalar(select(ShopAttributeDef).where(
        ShopAttributeDef.tenant_id == tenant_id,
        ShopAttributeDef.category_id == category_id,
        ShopAttributeDef.key == key))
    if existing:
        return existing
    obj = ShopAttributeDef(
        tenant_id=tenant_id, category_id=category_id, key=key,
        label=label or key, kind=kind, required=required,
        options=list(options or []), sort_order=sort_order, active=active)
    db.add(obj)
    await db.flush()
    return obj


async def list_attribute_defs(db, *, tenant_id: str,
                              category_id: str | None = None):
    stmt = select(ShopAttributeDef).where(
        ShopAttributeDef.tenant_id == tenant_id)
    if category_id:
        stmt = stmt.where(ShopAttributeDef.category_id == category_id)
    return list(await db.scalars(stmt.order_by(
        ShopAttributeDef.sort_order, ShopAttributeDef.key)))


async def set_product_attributes(db, *, tenant_id: str, product_id: str,
                                 values: dict[str, object]) -> list[ProductAttribute]:
    """按 attribute_def key 赋值；必填属性缺失抛 ValueError。"""
    product = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.id == product_id))
    if product is None:
        raise ValueError("product not found")
    defs = await list_attribute_defs(
        db, tenant_id=tenant_id, category_id=product.category_id)
    by_key = {d.key: d for d in defs}
    for d in defs:
        if d.required and d.active and not _nonempty(values.get(d.key)):
            raise ValueError(f"required attribute missing: {d.key}")
    for key in values:
        if key not in by_key:
            raise ValueError(f"unknown attribute: {key}")
    out = []
    for key, value in values.items():
        d = by_key[key]
        obj = await db.scalar(select(ProductAttribute).where(
            ProductAttribute.tenant_id == tenant_id,
            ProductAttribute.product_id == product_id,
            ProductAttribute.attribute_def_id == d.id))
        if obj is None:
            obj = ProductAttribute(
                tenant_id=tenant_id, product_id=product_id,
                attribute_def_id=d.id, value_json={"value": value})
            db.add(obj)
        else:
            obj.value_json = {"value": value}
        out.append(obj)
    await db.flush()
    return out


def _nonempty(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


async def set_bundle_items(db, *, tenant_id: str, product_id: str,
                           items: list[dict]) -> None:
    """重建捆绑子件。items: [{child_id, qty}]，qty 必须 > 0。"""
    product = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.id == product_id))
    if product is None:
        raise ValueError("product not found")
    if product.product_kind != "bundle":
        raise ValueError("product is not a bundle")
    await db.execute(delete(ProductBundleItem).where(
        ProductBundleItem.tenant_id == tenant_id,
        ProductBundleItem.parent_id == product_id))
    for item in items:
        child_id = str(item.get("child_id") or "")
        qty = int(item.get("qty") or 0)
        if not child_id or qty <= 0:
            raise ValueError("bundle item needs child_id and positive qty")
        child = await db.scalar(select(Product).where(
            Product.tenant_id == tenant_id, Product.id == child_id,
            Product.active.is_(True)))
        if child is None:
            raise ValueError(f"child product not found: {child_id}")
        db.add(ProductBundleItem(
            tenant_id=tenant_id, parent_id=product_id, child_id=child_id,
            qty=qty))
    await db.flush()


async def set_product_relations(db, *, tenant_id: str, product_id: str,
                                relations: list[dict]) -> None:
    """重建商品关系。relations: [{to_id, kind, sort_order}]。"""
    if await db.scalar(select(Product).where(
            Product.tenant_id == tenant_id, Product.id == product_id)) is None:
        raise ValueError("product not found")
    await db.execute(delete(ProductRelation).where(
        ProductRelation.tenant_id == tenant_id,
        ProductRelation.from_id == product_id))
    for rel in relations:
        to_id = str(rel.get("to_id") or "")
        kind = str(rel.get("kind") or "related")
        if kind not in RELATION_KINDS:
            raise ValueError(f"unknown relation kind: {kind}")
        if not to_id:
            raise ValueError("relation needs to_id")
        db.add(ProductRelation(
            tenant_id=tenant_id, from_id=product_id, to_id=to_id, kind=kind,
            sort_order=int(rel.get("sort_order") or 0)))
    await db.flush()


async def get_product_model(db, *, tenant_id: str, product_id: str) -> dict:
    """详情页额外数据：属性、捆绑子件、关系。"""
    attrs = list(await db.scalars(select(ProductAttribute).where(
        ProductAttribute.tenant_id == tenant_id,
        ProductAttribute.product_id == product_id)))
    defs = {d.id: d for d in await list_attribute_defs(db, tenant_id=tenant_id)}
    bundles = list(await db.scalars(select(ProductBundleItem).where(
        ProductBundleItem.tenant_id == tenant_id,
        ProductBundleItem.parent_id == product_id)))
    relations = list(await db.scalars(select(ProductRelation).where(
        ProductRelation.tenant_id == tenant_id,
        ProductRelation.from_id == product_id)
        .order_by(ProductRelation.kind, ProductRelation.sort_order)))
    return {
        "attributes": [{
            "key": (defs.get(a.attribute_def_id).key
                    if defs.get(a.attribute_def_id) else ""),
            "value": (a.value_json or {}).get("value"),
            "attribute_def_id": a.attribute_def_id,
        } for a in attrs if a.attribute_def_id in defs],
        "bundle_items": [{"child_id": b.child_id, "qty": b.qty}
                         for b in bundles],
        "relations": [{"to_id": r.to_id, "kind": r.kind,
                       "sort_order": r.sort_order} for r in relations],
    }


async def bundle_lines_for_order(db, *, tenant_id: str, product_id: str,
                                 requested_qty: int) -> list[dict]:
    """把捆绑商品展开为子件行，并校验库存。返回 [{product_id, qty}]。"""
    product = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.id == product_id))
    if product is None or product.product_kind != "bundle":
        return []
    items = list(await db.scalars(select(ProductBundleItem).where(
        ProductBundleItem.tenant_id == tenant_id,
        ProductBundleItem.parent_id == product_id)))
    lines = []
    for item in items:
        child = await db.scalar(select(Product).where(
            Product.tenant_id == tenant_id, Product.id == item.child_id,
            Product.active.is_(True)))
        if child is None:
            raise BundleStockError(f"bundle child not found: {item.child_id}")
        need = item.qty * requested_qty
        if (child.stock or 0) - (child.reserved_stock or 0) < need:
            raise BundleStockError(f"bundle child out of stock: {child.name}")
        lines.append({"product_id": child.id, "qty": need})
    return lines
