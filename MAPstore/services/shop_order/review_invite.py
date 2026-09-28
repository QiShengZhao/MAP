"""C6-2 评价邀请：妥投后按订单行幂等写入 review.invited 事件。

邀请由订单服务根据订单快照触发，但事实表 ReviewInviteOutbox 归 CATALOG；
shop_order 不直查 CATALOG 表，而是通过 Catalog RPC（本地兼容路径也显式使用
CATALOG-owned session）完成幂等写入。
"""
from sqlalchemy import select

from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ORDER
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client

get_order_db = get_db_for(ORDER)


async def enqueue_review_invites(db, *, order: Order, items=None) -> int:
    """Compatibility wrapper: emit catalog-owned invitation events via RPC."""
    if items is None:
        items = (await db.scalars(select(OrderItem).where(
            OrderItem.order_id == order.id))).all()
    order_data = {"id": order.id, "tenant_id": order.tenant_id,
                  "seller_tenant_id": getattr(order, "seller_tenant_id", ""),
                  "user_id": order.user_id}
    item_data = [{"id": item.id, "product_id": item.product_id}
                 for item in items]
    return await catalog_client.enqueue_review_invites(order_data, item_data,
                                                        db=db)


async def enqueue_review_invites_for_order_id(order_id: str) -> int:
    """读 ORDER 快照并交给 catalog RPC 写邀请 outbox。"""
    async for order_db in get_order_db():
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
    return await catalog_client.enqueue_review_invites(order_dict, item_rows)
