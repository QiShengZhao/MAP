"""批次 D · 订单操作服务：审计、改址、拆单/合单/改品/补发的公共底座。"""
from sqlalchemy import select

from app.infra.db_base import uid
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, OrderOperation


SPLIT = "split"
MERGE = "merge"
ADDRESS_CHANGE = "address_change"
ITEM_REPLACE = "item_replace"
RESHIPMENT = "reshipment"

ALLOWED_OPERATIONS = frozenset({
    SPLIT, MERGE, ADDRESS_CHANGE, ITEM_REPLACE, RESHIPMENT})


async def record_order_operation(db, *, tenant_id: str, order_id: str,
                                 operation: str, before: dict, after: dict,
                                 reason: str = "", order_item_id: str = "",
                                 actor_id: str = "",
                                 actor_kind: str = "user") -> OrderOperation:
    if operation not in ALLOWED_OPERATIONS:
        raise ValueError(f"unknown order operation: {operation}")
    row = OrderOperation(
        tenant_id=tenant_id, order_id=order_id, order_item_id=order_item_id,
        operation=operation, before_json=before or {}, after_json=after or {},
        reason=reason or "", actor_id=actor_id, actor_kind=actor_kind)
    db.add(row)
    await db.flush()
    return row


async def change_order_address(db, *, tenant_id: str, order_id: str,
                               address: dict, reason: str = "",
                               actor_id: str = "",
                               actor_kind: str = "user") -> Order:
    """改址：未发货前允许修改地址快照，写审计并保留 change_reason。"""
    order = await db.scalar(select(Order).where(
        Order.id == order_id, Order.tenant_id == tenant_id))
    if order is None:
        raise ValueError("order not found")
    if order.status in ("shipped", "delivered", "cancelled", "refunded"):
        raise ValueError("address can only change before shipping")
    before = dict(order.address or {})
    order.address = dict(address or {})
    order.change_reason = (reason or "")[:2000]
    await record_order_operation(
        db, tenant_id=tenant_id, order_id=order_id,
        operation=ADDRESS_CHANGE, before={"address": before},
        after={"address": order.address}, reason=reason,
        actor_id=actor_id, actor_kind=actor_kind)
    await db.flush()
    return order


async def replace_order_item(db, *, tenant_id: str, order_id: str,
                             order_item_id: str, replacement_product_id: str,
                             reason: str = "", actor_id: str = "",
                             actor_kind: str = "user") -> OrderItem:
    """改品：未发货行替换商品快照，原商品写入 original_item_id 审计链。

    库存扣减/回补由调用方在事务中处理，本函数只改订单行快照与审计。
    """
    order = await db.scalar(select(Order).where(
        Order.id == order_id, Order.tenant_id == tenant_id))
    if order is None:
        raise ValueError("order not found")
    if order.status in ("shipped", "delivered", "cancelled", "refunded"):
        raise ValueError("item can only change before shipping")
    item = await db.scalar(select(OrderItem).where(
        OrderItem.id == order_item_id, OrderItem.order_id == order_id,
        OrderItem.tenant_id == tenant_id))
    if item is None:
        raise ValueError("order item not found")
    before = {
        "product_id": item.product_id, "product_name": item.product_name,
        "unit_price_cents": item.unit_price_cents,
        "variant_id": item.variant_id, "variant_sku": item.variant_sku,
        "variant_label": item.variant_label,
    }
    item.original_item_id = item.original_item_id or item.id
    item.product_id = replacement_product_id
    item.product_name = replacement_product_id
    # 价格/规格快照由调用方在获取替换商品后覆盖；这里只建立审计链。
    await record_order_operation(
        db, tenant_id=tenant_id, order_id=order_id, order_item_id=item.id,
        operation=ITEM_REPLACE, before=before,
        after={"product_id": replacement_product_id}, reason=reason,
        actor_id=actor_id, actor_kind=actor_kind)
    await db.flush()
    return item


def _new_order_no(parent: Order, kind: str) -> str:
    return f"{parent.order_no}-{kind.upper()}-{uid()[:8]}"


async def _create_child_order(db, *, parent: Order, kind: str,
                              status: str, reason: str) -> Order:
    child = Order(
        tenant_id=parent.tenant_id, parent_order_id=parent.id,
        order_kind=kind, change_reason=reason,
        seller_tenant_id=parent.seller_tenant_id or parent.tenant_id,
        user_id=parent.user_id, order_no=_new_order_no(parent, kind),
        status=status, is_test=parent.is_test, currency=parent.currency,
        address=dict(parent.address or {}), guest_email=parent.guest_email,
        guest_token_hash=parent.guest_token_hash,
        payment_provider=parent.payment_provider,
        incoterm=parent.incoterm,
        fx_rate_to_usd=parent.fx_rate_to_usd)
    db.add(child)
    await db.flush()
    return child

def _copy_item_fields(item: OrderItem, child: Order, qty: int) -> OrderItem:
    original_qty = int(item.original_qty or item.qty or 1)
    return OrderItem(
        tenant_id=child.tenant_id, order_id=child.id,
        product_id=item.product_id, product_name=item.product_name,
        unit_price_cents=item.unit_price_cents, qty=qty,
        original_qty=original_qty, original_item_id=item.id,
        variant_id=item.variant_id, variant_sku=item.variant_sku,
        variant_label=item.variant_label,
        discount_cents=int(item.discount_cents or 0),
        tax_cents=int(item.tax_cents or 0),
        bundle_components=list(item.bundle_components or []))


async def split_order_item(db, *, tenant_id: str, order_id: str,
                           order_item_id: str, qty: int, reason: str = "",
                           actor_id: str = "",
                           actor_kind: str = "user") -> Order:
    """把订单行的一部分拆成子单。"""
    if qty <= 0:
        raise ValueError("split qty must be positive")
    parent = await db.scalar(select(Order).where(
        Order.id == order_id, Order.tenant_id == tenant_id))
    if parent is None:
        raise ValueError("order not found")
    if parent.status in ("shipped", "delivered", "cancelled", "refunded"):
        raise ValueError("cannot split after fulfillment or closure")
    item = await db.scalar(select(OrderItem).where(
        OrderItem.id == order_item_id, OrderItem.order_id == order_id,
        OrderItem.tenant_id == tenant_id))
    if item is None:
        raise ValueError("order item not found")
    allocated = int(item.allocated_qty or 0)
    if allocated + qty >= item.qty:
        raise ValueError("split qty must be smaller than remaining qty")
    original_qty = int(item.original_qty or item.qty or 1)
    before = {"order_id": parent.id, "order_item_id": item.id,
              "qty": item.qty, "allocated_qty": allocated, "split_qty": qty}
    child = await _create_child_order(db, parent=parent, kind="split",
                                      status=parent.status, reason=reason)
    child_item = _copy_item_fields(item, child, qty)
    child_item.discount_cents = int(item.discount_cents or 0) * qty // max(
        original_qty, 1)
    child_item.tax_cents = int(item.tax_cents or 0) * qty // max(
        original_qty, 1)
    child.subtotal_cents = item.unit_price_cents * qty
    child.discount_cents = child_item.discount_cents
    child.tax_cents = child_item.tax_cents
    child.total_cents = max(
        0, child.subtotal_cents - child.discount_cents + child.tax_cents)
    db.add(child_item)
    # 原行 qty 保持原始订购量不变，allocated_qty 记录已拆出数量。
    item.allocated_qty = allocated + qty
    await record_order_operation(
        db, tenant_id=tenant_id, order_id=order_id, order_item_id=item.id,
        operation=SPLIT, before=before,
        after={"child_order_id": child.id, "child_order_item_id": child_item.id,
               "split_qty": qty, "allocated_qty": item.allocated_qty},
        reason=reason, actor_id=actor_id, actor_kind=actor_kind)
    await db.flush()
    return child


async def merge_orders(db, *, tenant_id: str, order_ids: list[str],
                       reason: str = "", actor_id: str = "",
                       actor_kind: str = "user") -> Order:
    """把同买家同店铺未发货订单合并到保留的主单。

    不创建新订单：第一个订单为主单，其余订单标记 ``order_kind="merged"`` 并
    把行并入主单（同 product_id + variant_id 累加 qty/金额，否则整行转移）。
    """
    ids = list(dict.fromkeys(order_ids))
    if len(ids) < 2:
        raise ValueError("merge needs at least two distinct orders")
    orders = (await db.scalars(select(Order).where(
        Order.id.in_(ids), Order.tenant_id == tenant_id))).all()
    if len(orders) != len(ids):
        raise ValueError("order not found")
    by_id = {o.id: o for o in orders}
    main = by_id[ids[0]]
    for oid in ids[1:]:
        o = by_id[oid]
        if o.status not in ("pending_payment", "paid"):
            raise ValueError("only unpaid or unshipped orders can merge")
        if o.currency != main.currency:
            raise ValueError("cannot merge orders with different currencies")
        if o.user_id != main.user_id or o.guest_email != main.guest_email:
            raise ValueError("cannot merge orders from different buyers")
        if (o.seller_tenant_id or o.tenant_id) != (
                main.seller_tenant_id or main.tenant_id):
            raise ValueError("cannot merge orders from different sellers")

    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id.in_(ids), OrderItem.tenant_id == tenant_id))).all()
    main_items = [i for i in items if i.order_id == main.id]
    by_key = {(i.product_id, i.variant_id): i for i in main_items}
    for oid in ids[1:]:
        source = by_id[oid]
        for it in [i for i in items if i.order_id == oid]:
            key = (it.product_id, it.variant_id)
            target = by_key.get(key)
            if target is None:
                it.order_id = main.id
                by_key[key] = it
            else:
                target.qty += int(it.qty or 0)
                target.original_qty = (int(target.original_qty
                                           or target.qty or 0)
                                       + int(it.original_qty or it.qty or 0))
                target.discount_cents += int(it.discount_cents or 0)
                target.tax_cents += int(it.tax_cents or 0)
                await db.delete(it)
        source.parent_order_id = main.id
        source.order_kind = "merged"
        await record_order_operation(
            db, tenant_id=tenant_id, order_id=source.id,
            operation=MERGE,
            before={"order_id": source.id, "status": source.status},
            after={"parent_order_id": main.id}, reason=reason,
            actor_id=actor_id, actor_kind=actor_kind)

    main.subtotal_cents = sum(int(i.unit_price_cents or 0) * int(i.qty or 0)
                              for i in by_key.values())
    main.discount_cents = sum(int(i.discount_cents or 0)
                              for i in by_key.values())
    main.tax_cents = sum(int(i.tax_cents or 0) for i in by_key.values())
    main.total_cents = max(0, main.subtotal_cents - main.discount_cents
                           + main.tax_cents + int(main.shipping_fee_cents or 0))
    await db.flush()
    return main


async def reship_order_item(db, *, tenant_id: str, order_id: str,
                            order_item_id: str, qty: int = 1,
                            reason: str = "", actor_id: str = "",
                            actor_kind: str = "user") -> Order:
    """补发订单行：创建 reshipment 子单，不改原单。"""
    if qty <= 0:
        raise ValueError("reship qty must be positive")
    parent = await db.scalar(select(Order).where(
        Order.id == order_id, Order.tenant_id == tenant_id))
    if parent is None:
        raise ValueError("order not found")
    item = await db.scalar(select(OrderItem).where(
        OrderItem.id == order_item_id, OrderItem.order_id == order_id,
        OrderItem.tenant_id == tenant_id))
    if item is None:
        raise ValueError("order item not found")
    child = await _create_child_order(db, parent=parent, kind="reshipment",
                                      status="pending_payment", reason=reason)
    child_item = _copy_item_fields(item, child, qty)
    child.subtotal_cents = item.unit_price_cents * qty
    child.discount_cents = 0
    child.tax_cents = 0
    child.total_cents = child.subtotal_cents
    db.add(child_item)
    await record_order_operation(
        db, tenant_id=tenant_id, order_id=order_id, order_item_id=item.id,
        operation=RESHIPMENT,
        before={"order_id": parent.id, "order_item_id": item.id},
        after={"child_order_id": child.id, "child_order_item_id": child_item.id,
               "qty": qty},
        reason=reason, actor_id=actor_id, actor_kind=actor_kind)
    await db.flush()
    return child
