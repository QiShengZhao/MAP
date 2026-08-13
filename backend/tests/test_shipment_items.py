"""二期批次 B · B2-1：运单行明细表与「一单一运单」的解除。

守两件事：

1. 一个订单能存在多条 Shipment——此前 ``order_id`` 是 unique，部分发货是被
   DB 约束锁死的，不是没实现。这条测试直接是那个约束的反面。
2. 迁移 0084 的存量回填口径。回填是本迁移唯一有判断的部分，而测试环境用
   create_all 建表、根本不跑迁移，所以这里按路径加载迁移模块、执行**那一份**
   回填函数，不写副本。
"""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.domain.models import (Order, OrderItem, Shipment, ShipmentItem,
                               Tenant, PLATFORM_TENANT_SLUG)

pytestmark = pytest.mark.asyncio

ADDR = {"name": "J", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}

_MIGRATION = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
              / "20260813_0084_shipment_items.py")


def _migration():
    spec = importlib.util.spec_from_file_location("mig0084", _MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _platform(db):
    pt = await db.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db.add(pt)
        await db.flush()
    return pt


async def _order_with_lines(db, no: str, qtys=(3, 2)) -> Order:
    pt = await _platform(db)
    order = Order(tenant_id=pt.id, user_id="u-si", order_no=no,
                  status="paid", currency="USD", subtotal_cents=5000,
                  total_cents=5000, address=ADDR)
    db.add(order)
    await db.flush()
    for idx, qty in enumerate(qtys):
        db.add(OrderItem(tenant_id=pt.id, order_id=order.id,
                         product_id=f"p-{idx}", product_name=f"货{idx}",
                         unit_price_cents=1000, qty=qty))
    await db.commit()
    return order


async def _lines(db, order: Order):
    return (await db.scalars(select(OrderItem)
                             .where(OrderItem.order_id == order.id)
                             .order_by(OrderItem.product_id))).all()


# ------------------------------------------------------- 唯一约束已解除
async def test_one_order_can_have_multiple_shipments(db_session):
    """这条是 shipments.order_id 唯一约束的反面。

    约束还在的话第二条 Shipment 会直接 IntegrityError——部分发货就是这样被
    锁死的：ship_batch 遇到已有 shipment 时是覆写运单号，不是新建第二条，
    上一个包裹的追踪号就此消失。
    """
    order = await _order_with_lines(db_session, "SI-001")
    pt = await _platform(db_session)
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="ups", tracking_no="TRK-A"))
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="fedex", tracking_no="TRK-B"))
    await db_session.commit()

    n = await db_session.scalar(select(func.count()).select_from(Shipment)
                                .where(Shipment.order_id == order.id))
    assert n == 2, "一单多运单被拒——唯一约束还在"


async def test_shipment_items_record_which_lines_are_in_the_box(db_session):
    order = await _order_with_lines(db_session, "SI-002", qtys=(3, 2))
    lines = await _lines(db_session, order)
    pt = await _platform(db_session)
    ship = Shipment(tenant_id=pt.id, order_id=order.id, carrier="ups",
                    tracking_no="TRK-C")
    db_session.add(ship)
    await db_session.flush()
    # 只装第一行的 1 件：部分发货的最小形态
    db_session.add(ShipmentItem(tenant_id=pt.id, shipment_id=ship.id,
                                order_item_id=lines[0].id, qty=1))
    await db_session.commit()

    rows = (await db_session.scalars(select(ShipmentItem).where(
        ShipmentItem.shipment_id == ship.id))).all()
    assert len(rows) == 1
    assert (rows[0].order_item_id, rows[0].qty) == (lines[0].id, 1)


# ------------------------------------------------------- 0084 存量回填
async def test_backfill_covers_every_line_of_legacy_shipments(db_session):
    """存量口径：一条 shipment = 整单全发，每行全部 qty。

    这不是猜测——去掉唯一约束之前一单至多一条 shipment，且 ship_batch 扣每行
    全部 qty、没有子集参数，所以「发过货」必然等于「整单全发」。
    """
    order = await _order_with_lines(db_session, "SI-003", qtys=(3, 2))
    pt = await _platform(db_session)
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="ups", tracking_no="TRK-D"))
    await db_session.commit()

    conn = await db_session.connection()
    written = await conn.run_sync(
        lambda sync_conn: _migration().backfill_shipment_items(sync_conn))
    await db_session.commit()

    assert written == 2, "两行订单应回填两条明细"
    rows = (await db_session.scalars(select(ShipmentItem))).all()
    assert sorted(r.qty for r in rows) == [2, 3], "回填的数量不是各行全部 qty"


async def test_backfill_agrees_with_0083_shipped_qty(db_session):
    """明细必须与 0083 回填的汇总列对得上，否则两处记录同一事实却打架。"""
    order = await _order_with_lines(db_session, "SI-004", qtys=(4,))
    pt = await _platform(db_session)
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="ups", tracking_no="TRK-E"))
    await db_session.commit()

    conn = await db_session.connection()
    await conn.run_sync(
        lambda sync_conn: _migration().backfill_shipment_items(sync_conn))
    await db_session.commit()

    line = (await _lines(db_session, order))[0]
    detail = await db_session.scalar(
        select(func.coalesce(func.sum(ShipmentItem.qty), 0))
        .where(ShipmentItem.order_item_id == line.id))
    # 0083 对「有 shipment 的订单」回填 shipped_qty = qty，明细汇总必须相等
    assert int(detail) == line.qty


async def test_backfill_is_idempotent(db_session):
    """迁移可能被重跑（补跑、回滚重来）；重复插入会让明细凭空翻倍。"""
    order = await _order_with_lines(db_session, "SI-005", qtys=(2,))
    pt = await _platform(db_session)
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="ups", tracking_no="TRK-F"))
    await db_session.commit()

    mig = _migration()
    conn = await db_session.connection()
    first = await conn.run_sync(
        lambda sync_conn: mig.backfill_shipment_items(sync_conn))
    await db_session.commit()
    conn = await db_session.connection()
    second = await conn.run_sync(
        lambda sync_conn: mig.backfill_shipment_items(sync_conn))
    await db_session.commit()

    assert (first, second) == (1, 0), "第二次回填又写了一遍"
    total = await db_session.scalar(select(func.count())
                                    .select_from(ShipmentItem))
    assert total == 1


async def test_backfill_skips_orders_without_shipments(db_session):
    """未发货订单不该凭空长出运单明细。"""
    await _order_with_lines(db_session, "SI-006", qtys=(2,))
    conn = await db_session.connection()
    written = await conn.run_sync(
        lambda sync_conn: _migration().backfill_shipment_items(sync_conn))
    await db_session.commit()

    assert written == 0
    assert await db_session.scalar(
        select(func.count()).select_from(ShipmentItem)) == 0
