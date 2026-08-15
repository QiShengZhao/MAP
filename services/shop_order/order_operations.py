"""批次 D · 订单操作服务：审计、改址、拆单/合单/改品/补发的公共底座。"""
from sqlalchemy import select

from app.domain.models import Order, OrderItem, OrderOperation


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
