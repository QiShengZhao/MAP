"""ORDER-owned order operations with money, stock and replay invariants."""
from __future__ import annotations

import hashlib
import json
import logging

from sqlalchemy import select
from fastapi import HTTPException

from MAPstore.core.db_base import uid
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, OrderOperation

log = logging.getLogger("shop_order.order_operations")

SPLIT = "split"
MERGE = "merge"
ADDRESS_CHANGE = "address_change"
ITEM_REPLACE = "item_replace"
RESHIPMENT = "reshipment"
ALLOWED_OPERATIONS = frozenset({SPLIT, MERGE, ADDRESS_CHANGE, ITEM_REPLACE, RESHIPMENT})
_EDITABLE_STATUSES = frozenset({"pending_payment", "paid"})
_RESHIP_STATUSES = frozenset({"paid", "partially_shipped", "shipped", "delivered", "partially_refunded"})


def _derived_key(operation: str, *parts: object) -> str:
    return f"order-op:{operation}:{_request_hash(operation, *parts)[:40]}"


def _request_hash(operation: str, *parts: object) -> str:
    payload = json.dumps([operation, *parts], sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


async def _operation_for_key(db, *, tenant_id: str,
                             order_ids: list[str] | tuple[str, ...],
                             operation: str, operation_key: str):
    """Read a stable replay receipt from the immutable operation JSON."""
    if not operation_key:
        return None
    rows = (await db.scalars(select(OrderOperation).where(
        OrderOperation.tenant_id == tenant_id,
        OrderOperation.order_id.in_(list(order_ids)),
        OrderOperation.operation == operation))).all()
    return next((row for row in rows
                 if (row.after_json or {}).get("operation_key") == operation_key), None)


async def record_order_operation(db, *, tenant_id: str, order_id: str,
                                 operation: str, before: dict, after: dict,
                                 reason: str = "", order_item_id: str = "",
                                 actor_id: str = "", actor_kind: str = "user",
                                 operation_key: str = "",
                                 request_hash: str = "") -> OrderOperation:
    if operation not in ALLOWED_OPERATIONS:
        raise ValueError(f"unknown order operation: {operation}")
    receipt = dict(after or {})
    if operation_key:
        receipt["operation_key"] = operation_key
    if request_hash:
        receipt["request_hash"] = request_hash
    row = OrderOperation(
        tenant_id=tenant_id, order_id=order_id, order_item_id=order_item_id,
        operation=operation, before_json=before or {}, after_json=receipt,
        reason=reason or "", actor_id=actor_id, actor_kind=actor_kind)
    db.add(row)
    await db.flush()
    return row


async def _locked_order(db, *, tenant_id: str, order_id: str) -> Order:
    order = await db.scalar(select(Order).where(
        Order.id == order_id, Order.tenant_id == tenant_id).with_for_update())
    if order is None:
        raise ValueError("order not found")
    return order


async def _locked_item(db, *, tenant_id: str, order_id: str,
                       order_item_id: str) -> OrderItem:
    item = await db.scalar(select(OrderItem).where(
        OrderItem.id == order_item_id, OrderItem.order_id == order_id,
        OrderItem.tenant_id == tenant_id).with_for_update())
    if item is None:
        raise ValueError("order item not found")
    return item


def _assert_editable(order: Order) -> None:
    if order.status not in _EDITABLE_STATUSES:
        raise ValueError("order can only change before shipping")


def _part(total: int, piece: int, available: int) -> int:
    if total <= 0 or piece <= 0 or available <= 0:
        return 0
    return min(total, (total * piece) // available)


def _variant_label(variant) -> str:
    if variant is None:
        return ""
    options = _field(variant, "options", {}) or {}
    return ", ".join(f"{key}: {options[key]}" for key in sorted(options))


def _field(value, key: str, default=None):
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


async def _replacement_snapshot(db, *, tenant_id: str,
                                product_id: str, variant_id: str):
    """Resolve a replacement exclusively through the Catalog value boundary."""
    products = await catalog_client.products_brief([product_id], db=db)
    product = products.get(product_id)
    if product is None or _field(product, "tenant_id", "") != tenant_id:
        raise ValueError("replacement product not found")
    if not _field(product, "active", False):
        raise ValueError("replacement product is inactive")
    variants = list((await catalog_client.variants_brief([product_id], db=db)).get(product_id, []))
    if variant_id:
        variant = next((v for v in variants if _field(v, "id", "") == variant_id), None)
        if variant is None or not _field(variant, "active", False):
            raise ValueError("replacement variant not found")
    elif variants:
        raise ValueError("replacement variant is required")
    else:
        variant = None
    if _field(product, "product_kind", "simple") == "bundle":
        raise ValueError("bundle replacement is not supported safely")
    price = int(_field(variant, "price_cents", 0) or 0) or int(_field(product, "price_cents", 0) or 0)
    currency = str(_field(product, "currency", "") or "").upper()
    return product, variant, price, currency


def _stock_rows(item: OrderItem, qty: int) -> list[dict]:
    components = list(getattr(item, "bundle_components", None) or [])
    if components:
        return [{"product_id": str(row["product_id"]),
                 "variant_id": str(row.get("variant_id") or ""),
                 "qty": int(row["qty"]) * qty} for row in components]
    return [{"product_id": item.product_id,
             "variant_id": getattr(item, "variant_id", "") or "", "qty": qty}]


async def _compensate_swap(db, *, tenant_id: str, release_lines: list[dict],
                           deduct_lines: list[dict], operation_key: str) -> None:
    """Undo a committed Catalog swap when the ORDER write cannot finish."""
    try:
        result = await catalog_client.swap_stock(
            tenant_id=tenant_id, release_lines=release_lines,
            deduct_lines=deduct_lines,
            idempotency_key=f"{operation_key}:rollback", db=db)
        if not result.get("ok"):
            raise RuntimeError("Catalog rejected stock compensation")
    except Exception:  # noqa: BLE001 - turn an unsafe partial into 503 below
        log.exception("order operation stock compensation failed key=%s",
                      operation_key)
        raise HTTPException(503, "order operation compensation unavailable")


async def _compensate_deduction(db, *, tenant_id: str,
                                lines: list[dict], operation_key: str) -> None:
    """Release a reship deduction when its ORDER child cannot be persisted."""
    try:
        result = await catalog_client.adjust_stock(
            lines, tenant_id=tenant_id, release=True,
            idempotency_key=f"{operation_key}:rollback", db=db)
        if not result.get("ok"):
            raise RuntimeError("Catalog rejected reship compensation")
    except Exception:  # noqa: BLE001
        log.exception("reship stock compensation failed key=%s", operation_key)
        raise HTTPException(503, "order operation compensation unavailable")


async def change_order_address(db, *, tenant_id: str, order_id: str,
                               address: dict, reason: str = "",
                               actor_id: str = "", actor_kind: str = "user") -> Order:
    order = await _locked_order(db, tenant_id=tenant_id, order_id=order_id)
    if order.status in ("shipped", "delivered", "cancelled", "refunded"):
        raise ValueError("address can only change before shipping")
    before = dict(order.address or {})
    order.address = dict(address or {})
    order.change_reason = (reason or "")[:2000]
    await record_order_operation(db, tenant_id=tenant_id, order_id=order_id,
        operation=ADDRESS_CHANGE, before={"address": before},
        after={"address": order.address}, reason=reason,
        actor_id=actor_id, actor_kind=actor_kind)
    await db.flush()
    return order


async def replace_order_item(db, *, tenant_id: str, order_id: str,
                             order_item_id: str, replacement_product_id: str,
                             replacement_variant_id: str = "", reason: str = "",
                             actor_id: str = "", actor_kind: str = "user",
                             operation_key: str = "") -> OrderItem:
    """Replace a not-yet-shipped line with one Catalog snapshot and stock swap."""
    operation_key = operation_key or _derived_key(ITEM_REPLACE, order_id, order_item_id,
                                                  replacement_product_id, replacement_variant_id)
    request_hash = _request_hash(ITEM_REPLACE, order_id, order_item_id,
                                 replacement_product_id, replacement_variant_id)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=ITEM_REPLACE, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another item replacement")
        return await _locked_item(db, tenant_id=tenant_id, order_id=order_id,
                                  order_item_id=existing.order_item_id or order_item_id)
    order = await _locked_order(db, tenant_id=tenant_id, order_id=order_id)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=ITEM_REPLACE, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another item replacement")
        return await _locked_item(db, tenant_id=tenant_id, order_id=order_id,
                                  order_item_id=existing.order_item_id or order_item_id)
    _assert_editable(order)
    # A pending checkout may already have a provider session whose line-item
    # snapshot cannot be changed by this endpoint.  Replacing it underneath
    # that session would let the buyer pay for one product while ORDER fulfils
    # another; fail closed until a fresh checkout can be created.
    if order.status == "pending_payment" and any(
            getattr(order, field, "") for field in (
                "stripe_session_id", "waffo_session_id", "checkout_url",
                "payment_ref", "waffo_order_id")):
        raise ValueError("cannot replace an item with an active payment session")
    if int(order.refunded_cents or 0) > 0:
        raise ValueError("cannot replace a partially refunded order")
    item = await _locked_item(db, tenant_id=tenant_id, order_id=order_id,
                              order_item_id=order_item_id)
    remaining = int(item.qty or 0) - int(item.shipped_qty or 0)
    if remaining <= 0:
        raise ValueError("item has already shipped")
    product, variant, replacement_price, currency = await _replacement_snapshot(
        db, tenant_id=tenant_id, product_id=replacement_product_id,
        variant_id=(replacement_variant_id or "").strip())
    from MAPstore.services.sale_policy import validate_sale_policy
    if (item.sale_snapshot or {}).get("kind", "physical") != "physical":
        raise ValueError("this delivery type requires a new customer checkout for replacement")
    cfg = validate_sale_policy(vars(product) if not isinstance(product, dict) else product,
        country=(order.address or {}).get("country", ""))
    if cfg.kind != "physical":
        raise ValueError("replacement must preserve physical fulfillment")
    old_variant_id = getattr(item, "variant_id", "") or ""
    if (item.product_id, old_variant_id) == (replacement_product_id, replacement_variant_id or ""):
        raise ValueError("replacement is the same item")
    if currency and str(order.currency or "").upper() != currency:
        raise ValueError("replacement currency differs from order")
    old_price = int(item.unit_price_cents or 0)
    if replacement_price != old_price:
        raise ValueError("replacement price change requires payment adjustment")
    release_lines = _stock_rows(item, remaining)
    deduct_lines = [{"product_id": replacement_product_id,
                     "variant_id": _field(variant, "id", "") or "",
                     "qty": remaining}]
    stock = await catalog_client.swap_stock(
        tenant_id=order.seller_tenant_id or order.tenant_id,
        release_lines=release_lines, deduct_lines=deduct_lines,
        idempotency_key=operation_key, db=db)
    if not stock.get("ok"):
        raise ValueError("replacement stock unavailable")
    try:
        before = {"product_id": item.product_id, "product_name": item.product_name,
                  "unit_price_cents": old_price, "variant_id": old_variant_id,
                  "variant_sku": item.variant_sku, "variant_label": item.variant_label,
                  "qty": int(item.qty or 0), "stock_qty": remaining}
        item.original_item_id = item.original_item_id or item.id
        item.product_id = replacement_product_id
        item.product_name = str(_field(product, "name", "") or "")
        item.variant_id = _field(variant, "id", "") or ""
        item.variant_sku = _field(variant, "sku", "") or ""
        item.variant_label = _variant_label(variant)
        item.sale_snapshot = cfg.model_dump(mode="json")
        await record_order_operation(db, tenant_id=tenant_id, order_id=order_id,
            order_item_id=item.id, operation=ITEM_REPLACE, before=before,
            after={"product_id": item.product_id, "product_name": item.product_name,
                   "unit_price_cents": item.unit_price_cents,
                   "variant_id": item.variant_id, "variant_sku": item.variant_sku,
                   "variant_label": item.variant_label, "stock_qty": remaining},
            reason=reason, actor_id=actor_id, actor_kind=actor_kind,
            operation_key=operation_key, request_hash=request_hash)
        await db.flush()
    except Exception:
        await _compensate_swap(
            db, tenant_id=order.seller_tenant_id or order.tenant_id,
            release_lines=deduct_lines, deduct_lines=release_lines,
            operation_key=operation_key)
        raise
    return item


def _new_order_no(parent: Order, kind: str) -> str:
    return f"{parent.order_no}-{kind.upper()}-{uid()[:8]}"


async def _create_child_order(db, *, parent: Order, kind: str,
                              status: str, reason: str) -> Order:
    child = Order(tenant_id=parent.tenant_id, parent_order_id=parent.id,
        order_kind=kind, change_reason=(reason or "")[:2000],
        seller_tenant_id=parent.seller_tenant_id or parent.tenant_id,
        user_id=parent.user_id, order_no=_new_order_no(parent, kind),
        status=status, is_test=parent.is_test, currency=parent.currency,
        address=dict(parent.address or {}), guest_email=parent.guest_email,
        guest_token_hash=parent.guest_token_hash, payment_provider="",
        payment_ref="", waffo_order_id="", incoterm=parent.incoterm,
        fx_rate_to_usd=parent.fx_rate_to_usd)
    db.add(child)
    await db.flush()
    return child


def _copy_item_fields(item: OrderItem, child: Order, qty: int) -> OrderItem:
    if (item.sale_snapshot or {}).get("kind") == "subscription":
        raise ValueError("a billing subscription cannot be split into another order")
    return OrderItem(tenant_id=child.tenant_id, order_id=child.id,
        product_id=item.product_id, product_name=item.product_name,
        unit_price_cents=item.unit_price_cents, qty=qty, original_qty=qty,
        original_item_id=item.id, variant_id=item.variant_id,
        variant_sku=item.variant_sku, variant_label=item.variant_label,
        discount_cents=0, tax_cents=0,
        sale_snapshot=dict(item.sale_snapshot or {}), customization=dict(item.customization or {}),
        bundle_components=list(item.bundle_components or []))


async def split_order_item(db, *, tenant_id: str, order_id: str,
                           order_item_id: str, qty: int, reason: str = "",
                           actor_id: str = "", actor_kind: str = "user",
                           operation_key: str = "") -> Order:
    """Split a residual line and partition every order-level cent exactly."""
    if qty <= 0:
        raise ValueError("split qty must be positive")
    operation_key = operation_key or _derived_key(SPLIT, order_id, order_item_id, qty)
    request_hash = _request_hash(SPLIT, order_id, order_item_id, qty)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=SPLIT, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another split")
        child_id = (existing.after_json or {}).get("child_order_id")
        child = await db.get(Order, child_id) if child_id else None
        if child is None:
            raise ValueError("split receipt points to missing child")
        return child
    parent = await _locked_order(db, tenant_id=tenant_id, order_id=order_id)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=SPLIT, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another split")
        child_id = (existing.after_json or {}).get("child_order_id")
        child = await db.get(Order, child_id) if child_id else None
        if child is None:
            raise ValueError("split receipt points to missing child")
        return child
    _assert_editable(parent)
    # Splitting a paid order partitions an already-settled amount between the
    # parent and child.  A pending checkout has no safe shared-payment or
    # settlement allocation path here, so do not create two payable orders.
    if parent.status != "paid":
        raise ValueError("split requires a paid order")
    if int(parent.refunded_cents or 0) > 0:
        raise ValueError("cannot split a partially refunded order")
    item = await _locked_item(db, tenant_id=tenant_id, order_id=order_id,
                              order_item_id=order_item_id)
    available = int(item.qty or 0) - int(item.shipped_qty or 0)
    if qty >= available:
        raise ValueError("split qty must be smaller than remaining qty")
    before = {"order_id": parent.id, "order_item_id": item.id,
              "qty": int(item.qty or 0), "available_qty": available,
              "allocated_qty": int(item.allocated_qty or 0),
              "subtotal_cents": int(parent.subtotal_cents or 0),
              "shipping_fee_cents": int(parent.shipping_fee_cents or 0),
              "discount_cents": int(parent.discount_cents or 0),
              "tax_cents": int(parent.tax_cents or 0),
              "total_cents": int(parent.total_cents or 0)}
    child_subtotal = int(item.unit_price_cents or 0) * qty
    child_discount = _part(int(item.discount_cents or 0), qty, available)
    child_tax = _part(int(item.tax_cents or 0), qty, available)
    child_shipping = _part(int(parent.shipping_fee_cents or 0), qty, available)
    child_duty = _part(int(parent.duty_cents or 0), qty, available)
    if (child_subtotal > int(parent.subtotal_cents or 0)
            or child_shipping > int(parent.shipping_fee_cents or 0)
            or child_discount > int(parent.discount_cents or 0)
            or child_tax > int(parent.tax_cents or 0)
            or child_duty > int(parent.duty_cents or 0)):
        raise ValueError("order totals are inconsistent with split line")
    child_total = max(0, child_subtotal + child_shipping - child_discount + child_tax)
    if child_total > int(parent.total_cents or 0):
        raise ValueError("order total is inconsistent with split line")
    child = await _create_child_order(db, parent=parent, kind="split",
                                      status=parent.status, reason=reason)
    child_item = _copy_item_fields(item, child, qty)
    child_item.discount_cents, child_item.tax_cents = child_discount, child_tax
    child.subtotal_cents, child.shipping_fee_cents = child_subtotal, child_shipping
    child.discount_cents, child.tax_cents, child.duty_cents = child_discount, child_tax, child_duty
    child.total_cents = child_total
    child.base_amount_usd_cents = _part(int(parent.base_amount_usd_cents or 0),
                                        child.total_cents,
                                        max(1, int(parent.total_cents or 0)))
    item.qty = available - qty
    item.allocated_qty = int(item.allocated_qty or 0) + qty
    item.discount_cents = max(0, int(item.discount_cents or 0) - child_discount)
    item.tax_cents = max(0, int(item.tax_cents or 0) - child_tax)
    parent.subtotal_cents = max(0, int(parent.subtotal_cents or 0) - child_subtotal)
    parent.shipping_fee_cents = max(0, int(parent.shipping_fee_cents or 0) - child_shipping)
    parent.discount_cents = max(0, int(parent.discount_cents or 0) - child_discount)
    parent.tax_cents = max(0, int(parent.tax_cents or 0) - child_tax)
    parent.duty_cents = max(0, int(parent.duty_cents or 0) - child_duty)
    parent.total_cents = max(0, int(parent.total_cents or 0) - child.total_cents)
    parent.base_amount_usd_cents = max(0, int(parent.base_amount_usd_cents or 0) - int(child.base_amount_usd_cents or 0))
    db.add(child_item)
    await record_order_operation(db, tenant_id=tenant_id, order_id=order_id,
        order_item_id=item.id, operation=SPLIT, before=before,
        after={"child_order_id": child.id, "child_order_item_id": child_item.id,
               "split_qty": qty, "parent_remaining_qty": item.qty,
               "parent_total_cents": int(parent.total_cents or 0),
               "child_total_cents": int(child.total_cents or 0),
               "payment_shared_with_parent": parent.status == "paid"},
        reason=reason, actor_id=actor_id, actor_kind=actor_kind,
        operation_key=operation_key, request_hash=request_hash)
    await db.flush()
    return child


async def merge_orders(db, *, tenant_id: str, order_ids: list[str],
                       reason: str = "", actor_id: str = "",
                       actor_kind: str = "user", operation_key: str = "") -> Order:
    """Merge only all-unpaid or all-paid unshipped orders into the first id."""
    ids = list(dict.fromkeys(order_ids))
    if len(ids) < 2:
        raise ValueError("merge needs at least two distinct orders")
    operation_key = operation_key or _derived_key(MERGE, sorted(ids))
    request_hash = _request_hash(MERGE, sorted(ids))
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=ids,
                                        operation=MERGE, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another merge")
        main_id = (existing.after_json or {}).get("main_order_id") or ids[0]
        return await _locked_order(db, tenant_id=tenant_id, order_id=main_id)
    locked = (await db.scalars(select(Order).where(
        Order.id.in_(ids), Order.tenant_id == tenant_id).order_by(Order.id)
        .with_for_update())).all()
    if len(locked) != len(ids):
        raise ValueError("order not found")
    by_id = {row.id: row for row in locked}
    main = by_id[ids[0]]
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=ids,
                                        operation=MERGE, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another merge")
        main_id = (existing.after_json or {}).get("main_order_id") or ids[0]
        return await _locked_order(db, tenant_id=tenant_id, order_id=main_id)
    if any(row.order_kind == "merged" for row in locked):
        raise ValueError("merged orders cannot be merged again")
    if any(row.status not in ("pending_payment", "paid") for row in locked):
        raise ValueError("only unshipped pending or paid orders can merge")
    if len({row.status == "paid" for row in locked}) != 1:
        raise ValueError("cannot merge paid and unpaid orders")
    # An unpaid row with an existing provider session has a payment amount and
    # line snapshot outside this transaction.  Marking it merged would leave
    # a live session pointing at an order that no longer owns those lines.
    if any(row.status == "pending_payment" and any(
            getattr(row, field, "") for field in (
                "stripe_session_id", "waffo_session_id", "checkout_url",
                "payment_ref", "waffo_order_id")) for row in locked):
        raise ValueError("cannot merge pending orders with an active payment session")
    for row in locked:
        if int(row.refunded_cents or 0) > 0:
            raise ValueError("refunded orders cannot be merged")
        if row.user_id != main.user_id or row.guest_email != main.guest_email:
            raise ValueError("cannot merge orders from different buyers")
        if row.currency != main.currency:
            raise ValueError("cannot merge orders with different currencies")
        if (row.seller_tenant_id or row.tenant_id) != (main.seller_tenant_id or main.tenant_id):
            raise ValueError("cannot merge orders from different sellers")
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id.in_(ids), OrderItem.tenant_id == tenant_id)
        .with_for_update())).all()
    if any(int(item.shipped_qty or 0) > 0 or int(item.allocated_qty or 0) > 0 for item in items):
        raise ValueError("orders with allocated or shipped lines cannot merge")
    if any((item.sale_snapshot or {}).get("kind") == "subscription" for item in items):
        raise ValueError("subscription orders cannot merge")
    def merge_key(item):
        return (item.product_id, item.variant_id or "", int(item.unit_price_cents or 0),
                json.dumps(item.customization or {}, sort_keys=True, ensure_ascii=False),
                json.dumps(item.sale_snapshot or {}, sort_keys=True, ensure_ascii=False))
    main_items = [item for item in items if item.order_id == main.id]
    by_key = {merge_key(item): item for item in main_items}
    original_totals = {row.id: {"subtotal_cents": int(row.subtotal_cents or 0),
        "shipping_fee_cents": int(row.shipping_fee_cents or 0),
        "discount_cents": int(row.discount_cents or 0), "tax_cents": int(row.tax_cents or 0),
        "duty_cents": int(row.duty_cents or 0), "total_cents": int(row.total_cents or 0),
        "base_amount_usd_cents": int(row.base_amount_usd_cents or 0)} for row in locked}
    for oid in ids[1:]:
        source = by_id[oid]
        for item in [item for item in items if item.order_id == oid]:
            key = merge_key(item)
            target = by_key.get(key)
            if target is None:
                item.order_id = main.id
                by_key[key] = item
            else:
                target.qty += int(item.qty or 0)
                target.original_qty = int(target.original_qty or target.qty or 0) + int(item.original_qty or item.qty or 0)
                target.discount_cents += int(item.discount_cents or 0)
                target.tax_cents += int(item.tax_cents or 0)
                await db.delete(item)
        source.parent_order_id, source.order_kind, source.status = main.id, "merged", "merged"
        source.subtotal_cents = source.shipping_fee_cents = source.discount_cents = 0
        source.tax_cents = source.duty_cents = source.total_cents = 0
        source.refunded_cents = source.base_amount_usd_cents = 0
        await record_order_operation(db, tenant_id=tenant_id, order_id=source.id,
            operation=MERGE, before={"order_id": source.id, "status": original_totals[source.id],
                                     "payment_ref": source.payment_ref or ""},
            after={"main_order_id": main.id, "status": "merged", "financial_cents": 0,
                   "excluded_from_financials": True}, reason=reason, actor_id=actor_id,
            actor_kind=actor_kind, operation_key=operation_key,
            request_hash=request_hash)
    main.subtotal_cents = sum(v["subtotal_cents"] for v in original_totals.values())
    main.shipping_fee_cents = sum(v["shipping_fee_cents"] for v in original_totals.values())
    main.discount_cents = sum(v["discount_cents"] for v in original_totals.values())
    main.tax_cents = sum(v["tax_cents"] for v in original_totals.values())
    main.duty_cents = sum(v["duty_cents"] for v in original_totals.values())
    main.total_cents = sum(v["total_cents"] for v in original_totals.values())
    main.base_amount_usd_cents = sum(v["base_amount_usd_cents"] for v in original_totals.values())
    await db.flush()
    return main


async def reship_order_item(db, *, tenant_id: str, order_id: str,
                            order_item_id: str, qty: int = 1, reason: str = "",
                            actor_id: str = "", actor_kind: str = "user",
                            operation_key: str = "") -> Order:
    """Create a zero-payable after-sales child and deduct its stock once."""
    if qty <= 0:
        raise ValueError("reship qty must be positive")
    operation_key = operation_key or _derived_key(RESHIPMENT, order_id, order_item_id, qty)
    request_hash = _request_hash(RESHIPMENT, order_id, order_item_id, qty)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=RESHIPMENT, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another reshipment")
        child_id = (existing.after_json or {}).get("child_order_id")
        child = await db.get(Order, child_id) if child_id else None
        if child is None:
            raise ValueError("reship receipt points to missing child")
        return child
    parent = await _locked_order(db, tenant_id=tenant_id, order_id=order_id)
    existing = await _operation_for_key(db, tenant_id=tenant_id, order_ids=[order_id],
                                        operation=RESHIPMENT, operation_key=operation_key)
    if existing:
        if (existing.after_json or {}).get("request_hash") not in ("", request_hash):
            raise ValueError("idempotency key was already used for another reshipment")
        child_id = (existing.after_json or {}).get("child_order_id")
        child = await db.get(Order, child_id) if child_id else None
        if child is None:
            raise ValueError("reship receipt points to missing child")
        return child
    if parent.status not in _RESHIP_STATUSES:
        raise ValueError("reship requires a paid order")
    item = await _locked_item(db, tenant_id=tenant_id, order_id=order_id,
                              order_item_id=order_item_id)
    if qty > int(item.qty or 0):
        raise ValueError("reship qty exceeds original line quantity")
    if (item.sale_snapshot or {}).get("kind") in {"digital", "subscription"}:
        raise ValueError("nonphysical items cannot be reshipped")
    stock_lines = _stock_rows(item, qty)
    stock = await catalog_client.adjust_stock(
        stock_lines, tenant_id=parent.seller_tenant_id or parent.tenant_id,
        idempotency_key=operation_key, db=db)
    if not stock.get("ok"):
        raise ValueError("reship stock unavailable")
    try:
        child = await _create_child_order(db, parent=parent, kind="reshipment",
                                          status="paid", reason=reason)
        child_item = _copy_item_fields(item, child, qty)
        child.subtotal_cents = child.shipping_fee_cents = child.discount_cents = 0
        child.tax_cents = child.duty_cents = child.total_cents = 0
        child.base_amount_usd_cents = 0
        db.add(child_item)
        await record_order_operation(db, tenant_id=tenant_id, order_id=order_id,
            order_item_id=item.id, operation=RESHIPMENT,
            before={"order_id": parent.id, "order_item_id": item.id, "qty": qty,
                    "source_status": parent.status},
            after={"child_order_id": child.id, "child_order_item_id": child_item.id,
                   "qty": qty, "total_cents": 0, "payment_required": False,
                   "settlement_required": False, "cost_parent_order_id": parent.id},
            reason=reason, actor_id=actor_id, actor_kind=actor_kind,
            operation_key=operation_key, request_hash=request_hash)
        await db.flush()
    except Exception:
        await _compensate_deduction(
            db, tenant_id=parent.seller_tenant_id or parent.tenant_id,
            lines=stock_lines,
            operation_key=operation_key)
        raise
    return child
