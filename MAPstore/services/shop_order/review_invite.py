"""C6-2 评价邀请：妥投后按订单行幂等写入 review.invited 事件。

邀请属于订单域，放在 shop_order 而不是 shop_catalog——shop_catalog 不能直查
Order/OrderItem（见 test_db_boundaries）。这里同时写 ReviewInviteOutbox 幂等表
和 ERP outbox 事件；单库部署下两表同库，分库后按 CATALOG/ORDER 会话拆分。
"""
from sqlalchemy import select

from MAPstore.backend.domain.c6_ugc_models import ReviewInviteOutbox
from app.domain.models import Order, OrderItem
from MAPstore.services.shop_erp.events import enqueue_event


async def enqueue_review_invites(db, *, order: Order, items=None) -> int:
    """妥投后为每个订单行幂等写入 review.invited 事件。"""
    if items is None:
        items = (await db.scalars(select(OrderItem).where(
            OrderItem.order_id == order.id))).all()
    written = 0
    for item in items:
        existing = await db.scalar(select(ReviewInviteOutbox).where(
            ReviewInviteOutbox.tenant_id == (
                order.seller_tenant_id or order.tenant_id or ""),
            ReviewInviteOutbox.order_item_id == item.id))
        if existing:
            continue
        db.add(ReviewInviteOutbox(
            tenant_id=order.seller_tenant_id or order.tenant_id or "",
            order_id=order.id, order_item_id=item.id,
            user_id=order.user_id, product_id=item.product_id,
            status="pending"))
        await enqueue_event(
            db, tenant_id=order.seller_tenant_id or order.tenant_id or "",
            event_type="review.invited",
            idempotency_key=f"review-invite:{item.id}",
            aggregate_type="order_item", aggregate_id=item.id,
            payload={"order_id": order.id, "order_item_id": item.id,
                     "product_id": item.product_id, "user_id": order.user_id})
        written += 1
    await db.flush()
    return written


async def enqueue_review_invites_for_order_id(order_id: str) -> int:
    """跨库安全入口：ORDER 读订单行，CATALOG 写邀请 outbox/事件。"""
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG, ORDER

    async with session_for(ORDER) as order_db:
        order = await order_db.get(Order, order_id)
        if order is None:
            return 0
        items = (await order_db.scalars(select(OrderItem).where(
            OrderItem.order_id == order.id))).all()
        order_dict = {
            "id": order.id,
            "tenant_id": order.tenant_id,
            "seller_tenant_id": order.seller_tenant_id,
            "user_id": order.user_id,
        }
        item_rows = [{"id": item.id, "product_id": item.product_id}
                     for item in items]
    async with session_for(CATALOG) as db:
        class _Order:
            pass
        order_obj = _Order()
        order_obj.id = order_dict["id"]
        order_obj.tenant_id = order_dict["tenant_id"]
        order_obj.seller_tenant_id = order_dict["seller_tenant_id"]
        order_obj.user_id = order_dict["user_id"]
        item_objs = []
        for row in item_rows:
            obj = _Order()
            obj.id = row["id"]
            obj.product_id = row["product_id"]
            item_objs.append(obj)
        written = await enqueue_review_invites(db, order=order_obj,
                                                items=item_objs)
        await db.commit()
        return written
