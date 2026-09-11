"""二期批次 B · B1-1/B1-6：订单状态机。

守的是「状态只能沿合法路径走，且并发下不会被覆盖」。此前订单状态散在 11 处
直赋里，每处配一个临时 if——`ship_batch` 那处干脆没有守卫，创建批次到实际发货
之间订单被取消或退款，发货照样把状态覆写成 shipped。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.services.shop_order import order_statemachine as sm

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


# ---------------------------------------------------------------- B1-4 派生
def _ord(status="paid", total=10000, refunded=0):
    return SimpleNamespace(status=status, total_cents=total,
                           refunded_cents=refunded, order_no="D-1")


def _item(qty=3, shipped=0, refunded=0, cancelled=0):
    return SimpleNamespace(qty=qty, shipped_qty=shipped,
                           refunded_qty=refunded, cancelled_qty=cancelled)


def test_partial_refund_is_allowed_from_every_paid_state():
    """收了钱且没退完的任何状态都能进入部分退款。"""
    for s in (sm.PAID, sm.PARTIALLY_SHIPPED, sm.SHIPPED, sm.DELIVERED):
        assert sm.can_transition(s, sm.PARTIALLY_REFUNDED), s


def test_partial_refund_can_return_to_fulfilment():
    """部分退款不终止履约：没退的那部分货还是要发出去。"""
    assert sm.can_transition(sm.PARTIALLY_REFUNDED, sm.SHIPPED)
    assert sm.can_transition(sm.PARTIALLY_REFUNDED, sm.PARTIALLY_SHIPPED)
    assert sm.can_transition(sm.PARTIALLY_REFUNDED, sm.REFUNDED)


def test_derive_all_lines_shipped_is_shipped():
    assert sm.derive_status(_ord(), [_item(3, 3), _item(2, 2)]) == sm.SHIPPED


def test_derive_some_lines_shipped_is_partially_shipped():
    assert sm.derive_status(
        _ord(), [_item(3, 1), _item(2, 0)]) == sm.PARTIALLY_SHIPPED


def test_derive_full_refund_wins_over_shipping():
    assert sm.derive_status(
        _ord(refunded=10000), [_item(3, 3)]) == sm.REFUNDED


def test_derive_partial_refund_dominates_shipping_state():
    """退款态压过发货态——这是有损映射里定死的优先级，不是随手写的。

    买家和客服看订单时，「钱退了没、退了多少」比「发到哪一步」更要紧，
    也更容易因为看错而产生纠纷。要同时知道两个维度得读行级列。
    """
    assert sm.derive_status(
        _ord(refunded=3000), [_item(3, 1)]) == sm.PARTIALLY_REFUNDED
    assert sm.derive_status(
        _ord(refunded=3000), [_item(3, 3)]) == sm.PARTIALLY_REFUNDED


def test_derive_preserves_delivered():
    """delivered 来自承运商轨迹，行级量里没有任何信息能推出它。

    不显式保留就会被「行全发完 → shipped」打回去，妥投记录凭空消失。
    """
    assert sm.derive_status(
        _ord(status=sm.DELIVERED), [_item(3, 3)]) == sm.DELIVERED


def test_derive_all_lines_cancelled_is_cancelled():
    assert sm.derive_status(
        _ord(status=sm.CANCELLED), [_item(3, cancelled=3)]) == sm.CANCELLED


def test_derive_keeps_status_when_nothing_shipped():
    assert sm.derive_status(_ord(status=sm.PAID), [_item(3, 0)]) == sm.PAID
    assert sm.derive_status(_ord(status=sm.PAID), []) == sm.PAID


# ------------------------------------------------------- B1-5 状态集合契约
# 这组用例守的是一个**已经真实发生过**的缺陷：B1-4 加了 partially_refunded，
# 但散在 5 个文件、11 处的 `status in ("paid","shipped","delivered")` 白名单
# 没跟着改——订单一旦部分退款，后续退款与 RMA 审批全被 409 挡死，Stripe 侧
# 的第二次部分退款也不再记账（钱退了、账没记）。集合已收敛到状态机，下面把
# 「新增状态必须归类」这件事变成会红的断言。

def test_status_sets_only_contain_known_statuses():
    for name in ("PAID_STATUSES", "REFUNDABLE_STATUSES", "SHIPPABLE_STATUSES"):
        unknown = set(getattr(sm, name)) - set(sm.ALLOWED)
        assert not unknown, f"{name} 里有状态机不认识的状态：{unknown}"


def test_every_money_collected_status_counts_as_paid():
    """凡是能退款的状态都收过钱，就必须计入营收口径。

    漏一个的后果是营收报表里整笔订单凭空消失——不是少算退掉的那部分。
    """
    assert set(sm.REFUNDABLE_STATUSES) <= set(sm.PAID_STATUSES)


def test_partial_states_are_classified():
    """新增的两个部分态必须各就各位，否则就是又一次白名单漏改。"""
    assert sm.PARTIALLY_REFUNDED in sm.REFUNDABLE_STATUSES, "部分退款后退不了款"
    assert sm.PARTIALLY_REFUNDED in sm.PAID_STATUSES, "部分退款订单从营收消失"
    assert sm.PARTIALLY_REFUNDED in sm.SHIPPABLE_STATUSES, "剩余货发不出去"
    assert sm.PARTIALLY_SHIPPED in sm.REFUNDABLE_STATUSES
    assert sm.PARTIALLY_SHIPPED in sm.PAID_STATUSES
    assert sm.PARTIALLY_SHIPPED in sm.SHIPPABLE_STATUSES


def test_terminal_and_unpaid_states_are_not_refundable():
    """未付款/已取消/已退满都不该出现在退款或营收口径里。"""
    for s in (sm.PENDING_PAYMENT, sm.CANCELLED, sm.REFUNDED):
        assert s not in sm.REFUNDABLE_STATUSES, s
        assert s not in sm.PAID_STATUSES, s


def test_no_hardcoded_status_whitelist_survives():
    """全库不许再出现手抄的三态白名单——本次 bug 的根因就是手抄。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pattern = re.compile(r'"paid",\s*"shipped",\s*"delivered"')
    offenders = []
    for base in (root / "backend" / "app", root / "MAPstore" / "services"):
        for path in base.rglob("*.py"):
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(str(path.relative_to(root)))
    assert not offenders, (
        f"这些文件仍手抄状态白名单，请改用 order_statemachine 里的集合：{offenders}")
