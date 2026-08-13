"""二期批次 B · B1-1/B1-6：订单状态机。

守的是「状态只能沿合法路径走，且并发下不会被覆盖」。此前订单状态散在 11 处
直赋里，每处配一个临时 if——`ship_batch` 那处干脆没有守卫，创建批次到实际发货
之间订单被取消或退款，发货照样把状态覆写成 shipped。
"""
import pytest
from sqlalchemy import select, update

from app.domain.models import Order, Tenant, PLATFORM_TENANT_SLUG
from services.shop_order import order_statemachine as sm

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _order(db, status: str, no: str) -> Order:
    pt = await db.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db.add(pt)
        await db.flush()
    order = Order(tenant_id=pt.id, user_id="u-sm", order_no=no, status=status,
                  currency="USD", subtotal_cents=2000, total_cents=2000,
                  address=ADDR)
    db.add(order)
    await db.commit()
    return order


# ---------------------------------------------------------------- 迁移表
def test_every_status_is_a_key_in_the_table():
    """漏登一个状态，can_transition 会静默返回 False，看起来像「非法迁移」。"""
    reachable = {s for targets in sm.ALLOWED.values() for s in targets}
    assert reachable <= set(sm.ALLOWED), (
        f"这些状态是迁移目标但没有自己的条目：{reachable - set(sm.ALLOWED)}")


def test_cancelled_is_not_terminal():
    """超时取消后买家仍可能付款：cancelled 必须能复活成 paid 或退款。

    把 cancelled 当终态处理，这笔迟到的钱就既不履约也不退还——直接资损。
    """
    assert not sm.is_terminal(sm.CANCELLED)
    assert sm.can_transition(sm.CANCELLED, sm.PAID)
    assert sm.can_transition(sm.CANCELLED, sm.REFUNDED)


def test_refunded_is_the_only_terminal_state():
    assert sm.TERMINAL == {sm.REFUNDED}
    assert sm.ALLOWED[sm.REFUNDED] == frozenset()


def test_paid_cannot_go_back_to_cancelled():
    """钱已收就不能悄悄「取消」——必须走退款，留下资金痕迹。"""
    assert not sm.can_transition(sm.PAID, sm.CANCELLED)
    assert sm.can_transition(sm.PAID, sm.REFUNDED)


# ---------------------------------------------------------------- 迁移执行
async def test_legal_transition_persists_and_syncs_instance(db_session):
    """Core update 不会刷新已加载的 ORM 对象，必须同步内存值。

    不同步的话调用方紧接着读 order.status 拿到旧值，后续分支会走错。
    """
    order = await _order(db_session, sm.PENDING_PAYMENT, "SM-001")
    await sm.transition(db_session, order, sm.PAID, reason="webhook")
    await db_session.commit()

    assert order.status == sm.PAID, "内存实例没同步"
    fresh = await db_session.scalar(select(Order).where(
        Order.order_no == "SM-001"))
    assert fresh.status == sm.PAID


async def test_illegal_transition_raises_and_changes_nothing(db_session):
    order = await _order(db_session, sm.PENDING_PAYMENT, "SM-002")
    with pytest.raises(sm.InvalidOrderTransition):
        await sm.transition(db_session, order, sm.DELIVERED)
    await db_session.commit()

    fresh = await db_session.scalar(select(Order).where(
        Order.order_no == "SM-002"))
    assert fresh.status == sm.PENDING_PAYMENT


async def test_extra_fields_land_in_the_same_update(db_session):
    """配套字段与状态同一条 UPDATE：不会出现「状态变了但字段没变」。"""
    order = await _order(db_session, sm.PAID, "SM-003")
    await sm.transition(db_session, order, sm.REFUNDED,
                        extra={"refunded_cents": 2000})
    await db_session.commit()

    fresh = await db_session.scalar(select(Order).where(
        Order.order_no == "SM-003"))
    assert (fresh.status, fresh.refunded_cents) == (sm.REFUNDED, 2000)


async def test_concurrent_change_is_detected_not_overwritten(db_session):
    """CAS：状态已被并发方改走时抛 Stale，而不是覆盖对方的结果。

    真实场景是买家点取消的同时支付 webhook 正在确认——谁后写谁赢的话，订单
    会变成「已取消但钱已收」或「已支付但库存已回补」。
    """
    order = await _order(db_session, sm.PENDING_PAYMENT, "SM-004")
    # synchronize_session=False：只改库、不动本会话的身份映射，精确复现
    # 「别的会话/进程改了状态，我手上的实例还是旧值」。
    # 不加这个参数的话 SQLAlchemy 会顺手把内存实例也同步掉，就模拟不出并发了
    # ——这也说明本用例守的是跨会话场景，不是同会话内的自我覆盖。
    await db_session.execute(update(Order).where(Order.id == order.id)
                             .values(status=sm.PAID)
                             .execution_options(synchronize_session=False))
    await db_session.commit()
    assert order.status == sm.PENDING_PAYMENT      # 内存里仍是旧值

    with pytest.raises(sm.StaleOrderTransition):
        await sm.transition(db_session, order, sm.CANCELLED)

    # 选列而不是选实体：select(Order) 会把身份映射里那个「内存仍是旧值」的
    # 实例原样还给你，读不到真实行。这里要断言的恰恰是库里的值。
    db_status = await db_session.scalar(
        select(Order.status).where(Order.order_no == "SM-004"))
    assert db_status == sm.PAID, "并发方的结果被覆盖了"


async def test_transition_does_not_commit_by_default(db_session):
    """默认不提交：订单迁移总和退款/分账/库存绑在同一事务里。

    函数内部自作主张 commit 会把这些切成两半，出现「状态改了钱没退」。
    """
    order = await _order(db_session, sm.PAID, "SM-005")
    await sm.transition(db_session, order, sm.SHIPPED)
    await db_session.rollback()

    fresh = await db_session.scalar(select(Order).where(
        Order.order_no == "SM-005"))
    assert fresh.status == sm.PAID, "transition 自己提交了，回滚失效"


async def test_revival_path_works_end_to_end(db_session):
    """cancelled → paid → shipped：迟到支付复活后仍能正常履约。"""
    order = await _order(db_session, sm.CANCELLED, "SM-006")
    await sm.transition(db_session, order, sm.PAID, reason="late payment")
    await sm.transition(db_session, order, sm.SHIPPED)
    await db_session.commit()

    fresh = await db_session.scalar(select(Order).where(
        Order.order_no == "SM-006"))
    assert fresh.status == sm.SHIPPED
