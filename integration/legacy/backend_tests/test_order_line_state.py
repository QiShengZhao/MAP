"""二期批次 B · B1-3：OrderItem 行级列与存量回填口径。

行级列本身没什么可测的（默认 0 的整数列），真正有判断、也真正会出错的是
**迁移里的存量回填 SQL**。而测试环境用 create_all 建表、根本不跑迁移，
不专门测就等于没测——所以这里直接加载迁移模块里的那份 SQL 来执行，
测的是真货，不是它的副本。
"""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.core.db_bindings import ORDER
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment

pytestmark = pytest.mark.asyncio

ADDR = {"name": "J", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}

_MIGRATION = (Path(__file__).resolve().parents[3] / "thor" / "alembic" / "versions"
              / "20260813_0083_order_item_line_state.py")


def _backfill_sql() -> tuple[str, ...]:
    """按文件路径加载迁移模块（versions/ 不是包，import 不到）。"""
    spec = importlib.util.spec_from_file_location("mig0083", _MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.BACKFILL_SQL


@pytest.fixture
async def db_session(db_engines):
    """Run ORM and migration Core SQL against the ORDER physical owner.

    The repository-wide fixture routes mapped ORM classes with ``binds`` but
    an unqualified ``text()`` statement uses its PLATFORM default bind.  A
    migration is executed separately against each owner database, so this
    focused test needs a plain ORDER-bound session to exercise the real
    deployment topology.
    """
    factory = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)
    async with factory() as session:
        yield session


async def _order(db, no: str, status: str, qty: int = 3,
                 with_shipment: bool = False) -> Order:
    tenant_id = "tenant-line-state"
    order = Order(tenant_id=tenant_id, user_id="u-ls", order_no=no, status=status,
                  currency="USD", subtotal_cents=3000, total_cents=3000,
                  address=ADDR)
    db.add(order)
    await db.flush()
    db.add(OrderItem(tenant_id=tenant_id, order_id=order.id, product_id="p-1",
                     product_name="杯子", unit_price_cents=1000, qty=qty))
    if with_shipment:
        db.add(Shipment(tenant_id=tenant_id, order_id=order.id, carrier="ups",
                        tracking_no=f"TRK-{no}"))
    await db.commit()
    return order


async def _line(db, order: Order) -> OrderItem:
    line = await db.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    await db.refresh(line)      # 回填走的是 Core SQL，实例要重读才看得到
    return line


async def test_new_line_columns_default_to_zero(db_session):
    """新列必须有默认值：存量行不会因为加列而变成 NULL。"""
    order = await _order(db_session, "LS-000", "pending_payment")
    line = await _line(db_session, order)
    assert (line.shipped_qty, line.refunded_qty, line.returned_qty,
            line.cancelled_qty) == (0, 0, 0, 0)
    assert (line.discount_cents, line.tax_cents) == (0, 0)


async def test_backfill_marks_shipped_orders_as_fully_shipped(db_session):
    """B2 之前部分发货结构上不可能，所以发过货 = 整单全发。"""
    order = await _order(db_session, "LS-001", "shipped", qty=3)
    for stmt in _backfill_sql():
        await db_session.execute(text(stmt))
    await db_session.commit()

    assert (await _line(db_session, order)).shipped_qty == 3


async def test_backfill_uses_shipment_existence_not_just_status(db_session):
    """发货后又退款的订单，当前状态是 refunded——只看状态会把它漏成未发货。

    这是本次回填最容易写错的一条：B1-4 派生时会把一笔已发货订单当成未发货，
    进而算出错误的订单状态。
    """
    order = await _order(db_session, "LS-002", "refunded", qty=2,
                         with_shipment=True)
    for stmt in _backfill_sql():
        await db_session.execute(text(stmt))
    await db_session.commit()

    line = await _line(db_session, order)
    assert line.shipped_qty == 2, "有 shipment 记录却没被认成已发货"
    assert line.refunded_qty == 2


async def test_backfill_does_not_touch_unshipped_orders(db_session):
    """未发货订单保持 0——回填不能把「未发」写成「已发」。"""
    order = await _order(db_session, "LS-003", "paid", qty=5)
    for stmt in _backfill_sql():
        await db_session.execute(text(stmt))
    await db_session.commit()

    line = await _line(db_session, order)
    assert (line.shipped_qty, line.cancelled_qty,
            line.refunded_qty) == (0, 0, 0)


async def test_backfill_marks_cancelled_orders(db_session):
    order = await _order(db_session, "LS-004", "cancelled", qty=4)
    for stmt in _backfill_sql():
        await db_session.execute(text(stmt))
    await db_session.commit()

    line = await _line(db_session, order)
    assert line.cancelled_qty == 4
    assert line.shipped_qty == 0


async def test_backfill_leaves_amounts_alone(db_session):
    """discount/tax 不回填：历史只有订单级金额，行级分摊事后无法精确还原。

    留 0 表示「未分摊」，比写进一批似是而非的数字诚实——B3-1 起由下单流程
    正向写入。
    """
    order = await _order(db_session, "LS-005", "shipped")
    for stmt in _backfill_sql():
        await db_session.execute(text(stmt))
    await db_session.commit()

    line = await _line(db_session, order)
    assert (line.discount_cents, line.tax_cents) == (0, 0)
    assert line.returned_qty == 0, "退货明细在 JSON 里，本次不回填"
