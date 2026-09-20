"""C4 商品模型服务层：属性模板 / 属性赋值 / 捆绑 / 关系。"""
import hashlib
import json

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
        variant_id = str(item.get("variant_id") or "").strip()
        if not child_id or qty <= 0:
            raise ValueError("bundle item needs child_id and positive qty")
        child = await db.scalar(select(Product).where(
            Product.tenant_id == tenant_id, Product.id == child_id,
            Product.active.is_(True)))
        if child is None:
            raise ValueError(f"child product not found: {child_id}")
        variant = None
        if variant_id:
            from MAPstore.backend.domain.catalog_models import ProductVariant
            variant = await db.scalar(select(ProductVariant).where(
                ProductVariant.tenant_id == tenant_id,
                ProductVariant.id == variant_id,
                ProductVariant.product_id == child_id,
                ProductVariant.active.is_(True)))
            if variant is None:
                raise ValueError(f"child variant not found: {variant_id}")
        else:
            # A bundle pointing at a product with multiple sellable SKUs is
            # ambiguous. Do not silently select a SKU at checkout.
            from MAPstore.backend.domain.catalog_models import ProductVariant
            variant_count = await db.scalar(select(ProductVariant.id).where(
                ProductVariant.tenant_id == tenant_id,
                ProductVariant.product_id == child_id,
                ProductVariant.active.is_(True)).limit(1))
            if variant_count is not None or (getattr(child, "option_names", None) or []):
                raise ValueError("bundle child requires an explicit variant_id")
        db.add(ProductBundleItem(
            tenant_id=tenant_id, parent_id=product_id, child_id=child_id,
            variant_id=variant_id, qty=qty))
    # The counter is incremented on every accepted definition write. The
    # digest produced below also catches direct row edits and is therefore the
    # final quote-validation authority.
    product.bundle_version = int(getattr(product, "bundle_version", 1) or 1) + 1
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
        "bundle_items": [{"child_id": b.child_id,
                          "variant_id": getattr(b, "variant_id", "") or "",
                          "qty": b.qty}
                         for b in bundles],
        "relations": [{"to_id": r.to_id, "kind": r.kind,
                       "sort_order": r.sort_order} for r in relations],
    }


async def bundle_lines_for_order(db, *, tenant_id: str, product_id: str,
                                 requested_qty: int) -> list[dict]:
    """把捆绑商品展开为兼容的子件行，并校验库存。

    New callers should use :func:`bundle_snapshot_for_order`, which returns
    the immutable SKU/price/version facts needed by quote validation. This
    legacy helper intentionally keeps returning only ``product_id`` and total
    ``qty`` for existing stock-operation callers.
    """
    snapshot = await bundle_snapshot_for_order(
        db, tenant_id=tenant_id, product_id=product_id,
        requested_qty=requested_qty)
    return [{"product_id": line["product_id"], "qty": line["qty"]}
            for line in snapshot["lines"]]


async def bundle_snapshot_for_order(db, *, tenant_id: str, product_id: str,
                                    requested_qty: int) -> dict:
    """Return a read-only, complete bundle snapshot for quote/checkouts.

    ``composition_version`` is a digest of the current parent definition and
    every concrete child SKU plus its component quantity. It deliberately
    includes the SKU/price facts used by callers, so changing a child SKU or
    price cannot reuse a quote made from an older composition. ``bundle_version``
    is the Catalog-owned edit counter on the parent product.

    The returned ``lines`` are already expanded to requested quantity. Each
    line contains ``product_id``, ``variant_id``, ``sku``, ``qty`` (total),
    ``component_qty`` (per parent), ``unit_price_cents``, ``currency``,
    ``weight_g`` and ``zone_id``. No stock is mutated here.
    """
    if requested_qty < 1 or requested_qty > 99:
        raise BundleStockError("bundle quantity must be between 1 and 99")
    product = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.id == product_id))
    if product is None or product.product_kind != "bundle":
        return {"parent_id": product_id, "bundle_version": None,
                "composition_version": None, "components": [], "lines": []}
    items = list(await db.scalars(select(ProductBundleItem).where(
        ProductBundleItem.tenant_id == tenant_id,
        ProductBundleItem.parent_id == product_id).order_by(
            ProductBundleItem.child_id, ProductBundleItem.variant_id)))
    if not items:
        raise BundleStockError("bundle has no child items")

    from MAPstore.backend.domain.catalog_models import ProductVariant
    child_ids = [item.child_id for item in items]
    children = list(await db.scalars(select(Product).where(
        Product.tenant_id == tenant_id, Product.id.in_(child_ids),
        Product.active.is_(True))))
    by_id = {child.id: child for child in children}
    variants = list(await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == tenant_id,
        ProductVariant.id.in_([getattr(item, "variant_id", "") for item in items
                               if getattr(item, "variant_id", "")]))))
    variants_by_id = {variant.id: variant for variant in variants}
    components = []
    for item in items:
        child = by_id.get(item.child_id)
        if child is None:
            raise BundleStockError(f"bundle child not found: {item.child_id}")
        variant_id = getattr(item, "variant_id", "") or ""
        variant = variants_by_id.get(variant_id) if variant_id else None
        if variant_id and (variant is None or variant.product_id != child.id
                           or not variant.active):
            raise BundleStockError(f"bundle child SKU unavailable: {variant_id}")
        if not variant_id and (getattr(child, "option_names", None) or []):
            raise BundleStockError("bundle child requires an explicit variant_id")
        need = item.qty * requested_qty
        stock = variant.stock if variant is not None else child.stock
        if (stock or 0) < need:
            raise BundleStockError(f"bundle child out of stock: {child.name}")
        unit_price = ((variant.price_cents or child.price_cents)
                      if variant is not None else child.price_cents)
        weight_g = ((variant.weight_g or child.weight_g)
                    if variant is not None else child.weight_g)
        line = {
            "product_id": child.id,
            "variant_id": variant_id,
            "sku": (variant.sku if variant is not None else ""),
            "qty": need,
            "component_qty": item.qty,
            "unit_price_cents": int(unit_price or 0),
            "currency": str(child.currency or "").strip().upper(),
            "weight_g": int(weight_g or 0),
            "zone_id": str(getattr(child, "zone_id", "") or ""),
        }
        components.append(line)

    composition_body = [{key: line[key] for key in (
        "product_id", "variant_id", "sku", "component_qty",
        "unit_price_cents", "currency", "weight_g", "zone_id")}
        for line in components]
    composition_version = hashlib.sha256(json.dumps(
        {"parent_id": product.id, "components": composition_body},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return {
        "parent_id": product.id,
        "bundle_version": int(getattr(product, "bundle_version", 1) or 1),
        "composition_version": composition_version,
        # Keep the full component facts in the transport snapshot. The
        # digest above intentionally remains limited to stable composition
        # identity, while Order needs the expanded quantity for stock and the
        # concrete price/SKU/weight facts for quote verification.
        "components": [dict(line) for line in components],
        "lines": components,
    }
