"""二期批次 B · B5：汇率锁定。

守的是一件事：**历史订单的账不会因为今天改了汇率而改写**。

``fx_rates`` 是全局一行一币种、更新即覆盖的当前值表。在它之上做结算折算，等于
让所有历史结论都挂在一个随时会变的数上——运营改一次汇率，上个月的账就变了，
而且没有任何痕迹说明它变过。
"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain import erp_models  # noqa: F401  （下单会同步 ERP 库存）
from MAPstore.backend.domain.catalog_models import FxRate, FxRateHistory
from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry
from MAPstore.backend.platform_services.shop_fx import fx_rate_at, record_fx_change
from MAPstore.services.shop_common import to_usd_cents

from test_shop_round6 import _paid_order, _register, _setup_shop

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------ 折算取整
def test_conversion_rounds_to_whole_cents_immediately():
    """折算完立即取整：浮点不许在资金链路里继续传递。"""
    assert to_usd_cents(10_000, 1.0855) == 10_855
    assert to_usd_cents(333, 1.0855) == 361        # 361.47 → 361
    assert to_usd_cents(500, 1.0855) == 543        # 542.75 → 半值进位 543
    assert to_usd_cents(0, 1.0855) == 0
    assert to_usd_cents(10_000, 0) == 0            # 无汇率就是 0，不猜


def test_conversion_is_symmetric_for_negative_amounts():
    """冲回是负数流水，取整必须与入账对称。

    正负两侧用不同的舍入方向，同一笔订单的入账与冲回就抹不平，差额会永久
    挂在商家余额里——而且金额越小、笔数越多，越难看出来。
    """
    for amount in (1, 7, 333, 9_999):
        assert to_usd_cents(-amount, 1.0855) == -to_usd_cents(amount, 1.0855)


# ------------------------------------------------------------ B5-1 下单锁定
async def test_order_locks_the_rate_at_checkout(client, db_session,
                                                monkeypatch):
    """下单后改汇率，订单的折算结论不变——这就是「锁定」的全部含义。"""
    _, product = await _setup_shop(db_session)
    product.currency = "EUR"
    db_session.add(FxRate(currency="EUR", rate_to_usd=1.10))
    await db_session.commit()

    _, h = await _register(client, "fx1@x.com", "fx1")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    locked_rate = order.fx_rate_to_usd
    locked_usd = order.base_amount_usd_cents
    assert locked_rate == pytest.approx(1.10)
    assert locked_usd == to_usd_cents(order.total_cents, 1.10) > 0

    # 运营改汇率
    row = await db_session.get(FxRate, "EUR")
    row.rate_to_usd = 1.30
    await db_session.commit()
    await db_session.refresh(order)

    assert order.fx_rate_to_usd == pytest.approx(locked_rate)
    assert order.base_amount_usd_cents == locked_usd, (
        "改汇率改写了历史订单的折算金额——锁定没生效")


async def test_missing_rate_falls_back_to_face_value(client, db_session,
                                                     monkeypatch):
    """没配汇率的币种按面值记，不拿猜出来的汇率伪造精确度。"""
    _, product = await _setup_shop(db_session)
    product.currency = "JPY"
    await db_session.commit()
    _, h = await _register(client, "fx2@x.com", "fx2")
    order = await _paid_order(client, db_session, monkeypatch, h, product)

    assert order.fx_rate_to_usd == pytest.approx(1.0)
    assert order.base_amount_usd_cents == order.total_cents


async def test_usd_orders_need_no_conversion(client, db_session, monkeypatch):
    _, product = await _setup_shop(db_session)          # 默认 USD
    _, h = await _register(client, "fx3@x.com", "fx3")
    order = await _paid_order(client, db_session, monkeypatch, h, product)

    assert order.fx_rate_to_usd == pytest.approx(1.0)
    assert order.base_amount_usd_cents == order.total_cents


# ------------------------------------------------------------ B5-2 生效期历史
def test_history_writer_lives_on_the_platform_side():
    """写 fx_rate_history 的代码不许回到 MAPstore/services/shop_common.py。

    那是 order 域共享模块，跨库引用受 test_db_boundaries 的燃尽清单约束（只减
    不增）。第一版就是写在那里的，被边界测试挡了下来——把新表塞进白名单能让
    测试变绿，但那是把债越背越多。这条测试把「往回搬」这个动作本身钉死。
    """
    import inspect

    from MAPstore.services import shop_common

    assert not hasattr(shop_common, "record_fx_change")
    assert "FxRateHistory" not in inspect.getsource(shop_common)



async def test_rate_changes_close_the_previous_segment(db_session):
    """改汇率封存上一段、开新段，旧值可回溯。"""
    assert await record_fx_change(db_session, "EUR", 1.10) is True
    await db_session.commit()
    assert await record_fx_change(db_session, "EUR", 1.30) is True
    await db_session.commit()

    segs = (await db_session.scalars(
        select(FxRateHistory).where(FxRateHistory.currency == "EUR")
        .order_by(FxRateHistory.effective_from))).all()
    assert len(segs) == 2
    assert segs[0].rate_to_usd == pytest.approx(1.10)
    assert segs[0].effective_to is not None, "旧段没被封存，历史查询会命中两段"
    assert segs[1].effective_to is None, "新段必须是当前生效段"


async def test_unchanged_rate_opens_no_new_segment(db_session):
    """汇率没变就不开新段——定时任务每天跑一遍，否则历史表很快没法看。"""
    assert await record_fx_change(db_session, "GBP", 1.27) is True
    await db_session.commit()
    assert await record_fx_change(db_session, "GBP", 1.27) is False
    await db_session.commit()

    segs = (await db_session.scalars(select(FxRateHistory).where(
        FxRateHistory.currency == "GBP"))).all()
    assert len(segs) == 1


async def test_lookup_returns_none_when_no_segment_covers_the_time(db_session):
    """查不到就是查不到，不回落到当前值。

    「查不到」和「当时就是这个值」是两回事。混成一个返回值，对账时就会把今天
    的汇率当成历史事实——而那正是这一整批要消灭的东西。
    """
    from datetime import datetime, timedelta

    await record_fx_change(db_session, "CHF", 1.12)
    await db_session.commit()
    past = datetime.utcnow() - timedelta(days=30)
    assert await fx_rate_at(db_session, "CHF", past) is None
    assert await fx_rate_at(db_session, "CHF", datetime.utcnow()) == \
        pytest.approx(1.12)


# ------------------------------------------------------------ B5-3 台账折算
async def test_ledger_rows_carry_the_order_snapshot_rate(client, db_session,
                                                         monkeypatch):
    """台账用**订单快照**的汇率，不是记账当刻的。

    入账在支付时、冲回在退款时，中间隔着几天。两头各取各的当前汇率，同一笔
    订单就冲不平了。
    """
    from thor.domain.models import SellerShop
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_paid

    _, product = await _setup_shop(db_session)
    product.currency = "EUR"
    db_session.add(FxRate(currency="EUR", rate_to_usd=1.10))
    db_session.add(SellerShop(tenant_id=product.tenant_id,
                              store_slug="fx-seller", store_name="FX 卖家",
                              status="active", commission_rate_bps=1000))
    await db_session.commit()

    _, h = await _register(client, "fx4@x.com", "fx4")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              qty=2)
    order.seller_tenant_id = product.tenant_id
    assert "skipped" not in await accrue_order_paid(db_session, order)
    await db_session.commit()

    # 记账之后改汇率，已落库的折算值不该动
    row = await db_session.get(FxRate, "EUR")
    row.rate_to_usd = 1.30
    await db_session.commit()

    entries = (await db_session.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == product.tenant_id))).all()
    assert entries, "分账没计提，本用例是空跑"
    for e in entries:
        assert e.fx_rate_to_usd == pytest.approx(order.fx_rate_to_usd)
        assert e.usd_amount_cents == to_usd_cents(e.amount_cents,
                                                  order.fx_rate_to_usd)


async def test_balance_exposes_currency_mix_instead_of_summing_blindly(
        db_session):
    """多币种余额：面值合计保持原样，但必须标出它不可直接解读。

    静默把 balance_cents 改成折算值会直接改变商家看到的可提现金额——那是
    B0-1 的教训（不能静默切换商家的收入预期）。所以真相是**加出来**的，
    不是**改出来**的。
    """
    from MAPstore.backend.platform_services.shop_settlement import SALE, seller_balance

    for cur, amount, usd in (("USD", 1_000, 0), ("EUR", 2_000, 2_200)):
        db_session.add(SellerLedgerEntry(
            tenant_id="t-mix", entry_type=SALE, ref_id=f"o-{cur}",
            order_no=f"N-{cur}", amount_cents=amount, currency=cur,
            fx_rate_to_usd=1.10 if usd else 0.0, usd_amount_cents=usd))
    await db_session.commit()

    bal = await seller_balance(db_session, "t-mix")
    assert bal["balance_cents"] == 3_000          # 面值相加，历史行为不变
    assert bal["mixed_currency"] is True
    assert bal["currencies"] == {"USD": 1_000, "EUR": 2_000}
    assert bal["balance_usd_cents"] == 3_200      # 1000 + 2200


async def test_balance_refuses_to_convert_without_a_snapshot(db_session):
    """有一条外币流水缺快照，就不给美元合计——半真半假的精确值最危险。"""
    from MAPstore.backend.platform_services.shop_settlement import SALE, seller_balance

    db_session.add(SellerLedgerEntry(
        tenant_id="t-old", entry_type=SALE, ref_id="o-old", order_no="N-old",
        amount_cents=5_000, currency="EUR"))     # 0087 之前的存量流水
    await db_session.commit()

    bal = await seller_balance(db_session, "t-old")
    assert bal["balance_usd_cents"] is None, "用当前汇率给存量流水补了个数"
    assert bal["currencies"] == {"EUR": 5_000}
