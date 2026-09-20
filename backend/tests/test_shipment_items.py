"""二期批次 B · B2-1：运单行明细表与「一单一运单」的解除。

守两件事：

1. 一个订单能存在多条 Shipment——此前 ``order_id`` 是 unique，部分发货是被
   DB 约束锁死的，不是没实现。这条测试直接是那个约束的反面。
2. 迁移 0084 的存量回填口径。回填是本迁移唯一有判断的部分，而测试环境用
   create_all 建表、根本不跑迁移，所以这里按路径加载迁移模块、执行**那一份**
   回填函数，不写副本。
"""
import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.commerce_order_models import (Order, OrderItem,
                                                           ReturnRequest,
                                                           Shipment, ShipmentItem)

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

    # db_session routes Order-owned ORM models to the Order database.  Run the
    # raw migration SQL against that same owner binding, not the default
    # Platform connection.
    conn = await db_session.connection(bind_arguments={"mapper": Shipment})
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

    conn = await db_session.connection(bind_arguments={"mapper": Shipment})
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
    conn = await db_session.connection(bind_arguments={"mapper": Shipment})
    first = await conn.run_sync(
        lambda sync_conn: mig.backfill_shipment_items(sync_conn))
    await db_session.commit()
    conn = await db_session.connection(bind_arguments={"mapper": Shipment})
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
    conn = await db_session.connection(bind_arguments={"mapper": Shipment})
    written = await conn.run_sync(
        lambda sync_conn: _migration().backfill_shipment_items(sync_conn))
    await db_session.commit()

    assert written == 0
    assert await db_session.scalar(
        select(func.count()).select_from(ShipmentItem)) == 0


# ------------------------------------------------- B2-2 多运单消费侧
# 去掉唯一约束后，原来那批 db.scalar(select(Shipment)...) 不会报错，而是**静默
# 取任意一条**。下面这几条守的就是「取任意一条」会造成的具体损害。

def _fake_shipment(status="in_transit", sid="s1"):
    from types import SimpleNamespace
    return SimpleNamespace(id=sid, status=status, delivered_at=None,
                           order_id="o1")


def test_order_not_delivered_until_every_parcel_arrives():
    """第一个包裹签收不得把整单标妥投。

    订单妥投会启动售后窗口并影响结算——提前标记等于提前关掉买家的售后权利，
    而剩下的货可能还在路上甚至还没出库。
    """
    from types import SimpleNamespace
    from MAPstore.services.shop_order.tracking_poll import _apply_tracking_status

    order = SimpleNamespace(id="o1", status="shipped")
    first = _fake_shipment(sid="s1")
    second = _fake_shipment(sid="s2")

    _apply_tracking_status(first, order, "delivered", siblings=[second])
    assert first.status == "delivered"
    assert order.status == "shipped", "还有包裹在路上就把整单标妥投了"

    _apply_tracking_status(second, order, "delivered", siblings=[first])
    assert order.status == "delivered", "全部妥投后订单仍未收敛"


def test_single_shipment_behaviour_is_unchanged():
    """一单一运单是绝大多数情况，行为必须与 B2-1 之前完全一致。"""
    from types import SimpleNamespace
    from MAPstore.services.shop_order.tracking_poll import _apply_tracking_status

    order = SimpleNamespace(id="o1", status="shipped")
    _apply_tracking_status(_fake_shipment(), order, "delivered")
    assert order.status == "delivered"


def test_partially_shipped_order_never_flips_to_delivered():
    """只发了一部分的订单，即便这个包裹妥投也不算整单妥投。

    这一维不在 _apply_tracking_status 里判，由状态机的 ALLOWED 表兜住
    （没有 partially_shipped -> delivered 这条边）。本用例把这个依赖钉死，
    免得日后有人往表里随手补一条边。
    """
    from types import SimpleNamespace
    from MAPstore.services.shop_order.tracking_poll import _apply_tracking_status

    order = SimpleNamespace(id="o1", status="partially_shipped")
    _apply_tracking_status(_fake_shipment(), order, "delivered")
    assert order.status == "partially_shipped"


async def test_confirm_receipt_marks_every_parcel(db_session):
    """买家确认收货是对整单的确认，每个包裹都要标妥投。

    此前是 scalar()，多运单下只标到任取的一条，其余永远停在 in_transit——
    轨迹轮询会继续查它们，页面上也一直显示「还在路上」。
    """
    from MAPstore.services.shop_order.api import confirm_receipt
    from types import SimpleNamespace

    order = await _order_with_lines(db_session, "SI-007")
    order.status = "shipped"
    pt = await _platform(db_session)
    for i, carrier in enumerate(("ups", "fedex")):
        db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                                carrier=carrier, tracking_no=f"TRK-G{i}",
                                status="in_transit"))
    await db_session.commit()

    await confirm_receipt(order.id,
                          auth=SimpleNamespace(user_id=order.user_id),
                          db=db_session)

    rows = (await db_session.scalars(select(Shipment).where(
        Shipment.order_id == order.id))).all()
    assert [s.status for s in rows] == ["delivered", "delivered"]
    assert all(s.delivered_at is not None for s in rows)


async def test_confirm_receipt_keeps_after_sales_open_after_partial_refund(db_session):
    """退款优先的聚合状态不能阻断已发出包裹的收货确认。"""
    from MAPstore.services.shop_order.api import (ReturnRequestIn,
                                                   confirm_receipt,
                                                   create_return)
    from types import SimpleNamespace

    order = await _order_with_lines(db_session, "SI-007-PARTIAL")
    order.status = "partially_refunded"
    order.refunded_cents = 1000
    pt = await _platform(db_session)
    db_session.add(Shipment(tenant_id=pt.id, order_id=order.id,
                            carrier="ups", tracking_no="TRK-G-PARTIAL",
                            status="in_transit"))
    await db_session.commit()

    result = await confirm_receipt(order.id,
                                   auth=SimpleNamespace(user_id=order.user_id),
                                   db=db_session)

    await db_session.refresh(order)
    assert result == {"ok": True, "status": "delivered"}
    assert order.status == "delivered"

    rma = await create_return(
        order.id, ReturnRequestIn(reason="partial refund follow-up"),
        auth=SimpleNamespace(user_id=order.user_id, tenant_id=pt.id),
        db=db_session)
    assert rma["refund_amount_cents"] == order.total_cents - order.refunded_cents

    persisted_rma = await db_session.get(ReturnRequest, rma["id"])
    persisted_rma.status = "refunded"
    await db_session.commit()
    with pytest.raises(HTTPException) as exc:
        await create_return(
            order.id, ReturnRequestIn(reason="duplicate physical units"),
            auth=SimpleNamespace(user_id=order.user_id, tenant_id=pt.id),
            db=db_session)
    assert getattr(exc.value, "status_code", None) == 409


async def test_order_detail_exposes_every_shipment(db_session):
    """公开负载给出全部运单；单数字段保留但指向**最近**一条，不是任取一条。"""
    from MAPstore.services.shop_order.api import _order_detail_payload

    order = await _order_with_lines(db_session, "SI-008", qtys=(3, 2))
    lines = await _lines(db_session, order)
    pt = await _platform(db_session)
    first = Shipment(tenant_id=pt.id, order_id=order.id, carrier="ups",
                     tracking_no="TRK-H1",
                     shipped_at=datetime(2026, 8, 10, 9, 0))
    second = Shipment(tenant_id=pt.id, order_id=order.id, carrier="fedex",
                      tracking_no="TRK-H2",
                      shipped_at=datetime(2026, 8, 12, 9, 0))
    db_session.add_all([first, second])
    await db_session.flush()
    db_session.add(ShipmentItem(tenant_id=pt.id, shipment_id=first.id,
                                order_item_id=lines[0].id, qty=1))
    await db_session.commit()

    payload = await _order_detail_payload(db_session, order)

    assert [s["tracking_no"] for s in payload["shipments"]] == ["TRK-H1",
                                                               "TRK-H2"]
    assert payload["shipment"]["tracking_no"] == "TRK-H2", "单数字段不是最近一条"
    # 部分发货的意义在这份明细上：先发了哪一行、几件
    assert payload["shipments"][0]["items"] == [
        {"order_item_id": lines[0].id, "product_name": "货0", "qty": 1}]
    assert payload["shipments"][1]["items"] == []
