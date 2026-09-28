"""商家结算：订单分账计提、退款冲回、余额与提现。

分账口径（卖家视角，单位分）：
- 结算基数 = subtotal_cents - discount_cents（商品净额）
  运费与税费归平台：平台统一承运与报税，不进商家结算。
- 平台抽成 = 基数 × commission_rate_bps / 10000（四舍五入），下单店铺费率快照。
- 商家应得 = 基数 - 抽成。

余额恒等式：可提现余额 = SUM(seller_ledger_entries.amount_cents)。
提现申请即写负向流水冻结，驳回写反向流水退回，天然防重复提现。
平台自营店铺（抽成 0 且租户 = 平台租户）不进台账，避免自我结算噪音。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from types import SimpleNamespace

from sqlalchemy import func, select

from MAPstore.core.config import settings
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.core.dto import ns
from MAPstore.backend.domain.commerce_order_models import Order, SellerLedgerEntry, SellerPayout
# 金额舍入的**唯一**实现：半值进位、纯整数。税费链路一直用它，B3-2 起
# 抽成也用它，两套约定并存造成的一两分差额就此消失。
from MAPstore.backend.platform_services.shop_tax import _round_div

log = logging.getLogger(__name__)

# 时间预设 → 相对天数 / 季度起点
_PRESET_DAYS = {"7d": 7, "30d": 30, "90d": 90}


def _preset_from_date(preset: str | None) -> datetime | None:
    """把预设转换为 from_date（UTC）。quarter=本季度首月1日。"""
    if not preset:
        return None
    now = datetime.utcnow()
    if preset == "quarter":
        return now.replace(month=((now.month - 1) // 3) * 3 + 1, day=1,
                           hour=0, minute=0, second=0, microsecond=0)
    days = _PRESET_DAYS.get(preset)
    if days:
        return now - timedelta(days=days)
    return None


def _period_expr(dialect: str, period: str):
    """按 dialect 生成周期分桶表达式（month→YYYY-MM / day→YYYY-MM-DD）。"""
    if dialect == "postgresql":
        fmt = "YYYY-MM" if period == "month" else "YYYY-MM-DD"
        return func.to_char(SellerLedgerEntry.created_at, fmt)
    # sqlite / 默认
    fmt = "%Y-%m" if period == "month" else "%Y-%m-%d"
    return func.strftime(fmt, SellerLedgerEntry.created_at)

# 台账流水类型
SALE = "sale"
COMMISSION = "commission"
REFUND = "refund"
COMMISSION_REFUND = "commission_refund"
PAYOUT = "payout"
PAYOUT_REVERSAL = "payout_reversal"


def settlement_base_cents(order: Order) -> int:
    """结算基数：商品净额（运费/税费归平台）。"""
    return max(0, int(order.subtotal_cents or 0) - int(order.discount_cents or 0))


def commission_cents(base: int, rate_bps: int) -> int:
    """平台抽成（半值进位到分，非负且不超过基数）。

    二期批次 B · B3-2：改用 ``shop_tax._round_div``，与税费链路同一套舍入约定。
    原来的 ``int(round(base * rate_bps / 10000))`` 有两个毛病：

    1. ``round()`` 是**银行家舍入**——``round(0.5)`` 得 0 而 ``round(1.5)`` 得 2。
       同样是「正好半分」，结果取决于整数部分的奇偶，说不出道理，也与税费那边
       的半值进位不一致。两套约定并存，对账时永远差那么一两分。
    2. 它走**浮点**。金额一律用整数分算正是为了不引入浮点误差，这里破了例。

    改动会让「正好半分」的抽成额变化 1 分。既有台账不受影响（历史流水已落库），
    冲回也改读台账实际值（见 ``_accrued_fee_cents``），所以计提在改动之前、
    冲回在之后的订单不会两边对不上。
    """
    if base <= 0 or rate_bps <= 0:
        return 0
    return min(base, _round_div(base * rate_bps, 10000))


async def _seller_shop(db, tenant_id: str) -> SimpleNamespace | None:
    """Read the platform-owned shop as a boundary snapshot.

    SellerShop belongs to the platform database.  Order is a separate owner in
    production, so selecting that ORM model on the Order session raises
    ``UndefinedTable`` and the caller's settlement SAVEPOINT silently skips
    the seller ledger.  PlatformClient uses the internal RPC in split mode and
    its same-session compatibility path in a monolith/test.
    """
    if not tenant_id:
        return None
    snapshot = await platform_client.seller_shop_by_tenant(tenant_id, db=db)
    if not snapshot.get("exists"):
        return None
    return ns(snapshot)


async def _has_entry(db, ref_id: str, entry_type: str) -> bool:
    return bool(await db.scalar(select(SellerLedgerEntry.id).where(
        SellerLedgerEntry.ref_id == ref_id,
        SellerLedgerEntry.entry_type == entry_type)))


def _order_fx(order) -> float:
    """记账用的汇率：只认**订单下单时锁定的那个**（B5-3）。

    绝不能取记账当刻的汇率——入账在支付时、冲回在退款时，中间隔着几天。两头
    各用各的汇率，同一笔订单的入账与冲回就抹不平，差额永久挂在商家余额里。

    0 表示这笔订单没有快照（0087 之前的存量单）。这时宁可不写折算值，也不要
    用今天的汇率补一个——那是把当前值伪装成历史事实。
    """
    rate = float(getattr(order, "fx_rate_to_usd", 0) or 0)
    return rate if rate > 0 else 0.0


def _usd_fields(amount_cents: int, rate: float) -> dict:
    """台账行的美元折算字段；无快照时留 0（= 无记录，不参与跨币种汇总）。"""
    if rate <= 0:
        return {}
    from MAPstore.services.shop_common import to_usd_cents
    return {"fx_rate_to_usd": rate,
            "usd_amount_cents": to_usd_cents(amount_cents, rate)}


async def accrue_order_paid(db, order: Order) -> dict:
    """订单支付成功 → 写销售额入账 + 平台抽成出账（幂等）。

    返回 {"skipped": 原因} 或 {"base_cents", "commission_cents", "net_cents"}。
    调用方负责 commit（挂在支付确认同一事务内，避免分账丢单）。
    """
    seller = (order.seller_tenant_id or "").strip()
    if not seller:
        return {"skipped": "no_seller"}
    shop = await _seller_shop(db, seller)
    if shop is None:
        return {"skipped": "no_shop"}
    if shop.store_slug == "platform":
        return {"skipped": "platform_self_operated"}
    if await _has_entry(db, order.id, SALE):
        return {"skipped": "already_accrued"}

    base = settlement_base_cents(order)
    rate = int(shop.commission_rate_bps or 0)
    fee = commission_cents(base, rate)
    fx = _order_fx(order)
    db.add(SellerLedgerEntry(
        tenant_id=seller, entry_type=SALE, ref_id=order.id,
        order_no=order.order_no, amount_cents=base, currency=order.currency,
        commission_rate_bps=rate, memo="订单支付成功，商品净额入账",
        **_usd_fields(base, fx)))
    if fee:
        db.add(SellerLedgerEntry(
            tenant_id=seller, entry_type=COMMISSION, ref_id=order.id,
            order_no=order.order_no, amount_cents=-fee,
            currency=order.currency, commission_rate_bps=rate,
            memo=f"平台抽成 {rate / 100:.2f}%", **_usd_fields(-fee, fx)))
    await db.flush()
    log.info("settlement accrued order=%s seller=%s base=%d fee=%d",
             order.order_no, seller, base, fee)
    return {"base_cents": base, "commission_cents": fee,
            "net_cents": base - fee}


async def _reversed_so_far(db, seller: str, order_id: str) -> tuple[int, int]:
    """该订单已冲回的（商品净额, 抽成返还），均为非负数。

    按 ref_id 前缀匹配：历次部分退的 ref_id 是 ``order.id:<累计已退金额>``，
    首次无 event_key 时就是 ``order.id`` 本身。
    """
    rows = (await db.execute(
        select(SellerLedgerEntry.entry_type,
               func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
        .where(SellerLedgerEntry.tenant_id == seller,
               SellerLedgerEntry.entry_type.in_((REFUND, COMMISSION_REFUND)),
               SellerLedgerEntry.ref_id.like(f"{order_id}%"))
        .group_by(SellerLedgerEntry.entry_type))).all()
    by_type = {t: int(v or 0) for t, v in rows}
    return -by_type.get(REFUND, 0), by_type.get(COMMISSION_REFUND, 0)


async def _accrued_rate_bps(db, seller: str, order_id: str) -> int | None:
    """取计提销售额时快照的抽成费率。

    **必须用快照而非店铺当前费率**：费率若在下单与售后之间被调整过，按新
    费率冲回会与当初计提的抽成对不上，差额永久留在台账里。
    """
    return await db.scalar(select(SellerLedgerEntry.commission_rate_bps).where(
        SellerLedgerEntry.tenant_id == seller,
        SellerLedgerEntry.ref_id == order_id,
        SellerLedgerEntry.entry_type == SALE))


async def _accrued_fee_cents(db, seller: str, order_id: str) -> int | None:
    """取该订单**实际计提**的抽成额（正数）；没有抽成流水时返回 None。

    冲回必须以台账实录为准，不能重算。重算在两种情况下会与实录分叉：舍入
    约定被改过（B3-2 就改了一次），或抽成公式将来演进。分叉出来的那一两分
    永远冲不平，会一直挂在可提现余额里——数额小，但每笔都留一点，且没有任何
    机制会把它清掉。

    ``COMMISSION`` 流水的 ``amount_cents`` 记的是负数，这里取绝对值。
    """
    total = await db.scalar(
        select(func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
        .where(SellerLedgerEntry.tenant_id == seller,
               SellerLedgerEntry.ref_id == order_id,
               SellerLedgerEntry.entry_type == COMMISSION))
    if total is None:
        return None
    return -int(total) if int(total) else None


async def accrue_order_refund(db, order: Order, refunded_cents: int,
                              event_key: str = "", *,
                              goods_cents: int | None = None) -> dict:
    """订单退款 → 冲回商家销售额与抽成。

    ``refunded_cents`` 是**实际退给买家的钱**（含税含运的总额空间）。
    ``goods_cents`` 是这笔钱里属于商品净额的部分：调用方知道就传，
    不知道传 None 走按比例分摊兜底。

    **为什么必须区分这两者**：退款金额本身不携带构成信息。同样退 10000，
    可能是「整单按比例切一刀」，也可能是「商品全退、税与运费不退」——
    RMA 退货就是后者（``suggested_refund_cents`` 只算商品价）。此前一律
    按 ``退款额 / total_cents`` 的比例冲回，而 total_cents 含税含运、结算
    基数不含，于是买家把货全退了、商家账上却还挂着虚假销售额：19% VAT 的
    订单只冲回约 84%，剩下那截永久变成可提现余额，是实打实的资损。

    另有两条兜底：
    - 累计冲回额不超过原计提基数（多次部分退的舍入不会越冲越多）；
    - 钱退满（``order.refunded_cents`` ≥ ``total_cents``）时把余额一次
      冲平，不留舍入残渣。

    支持多次部分退款：event_key 传本次退款后的累计已退金额，
    幂等键 = order.id:event_key，重复回调同一笔不会重复冲账。
    """
    seller = (order.seller_tenant_id or "").strip()
    if not seller or refunded_cents <= 0:
        return {"skipped": "no_seller_or_amount"}
    if not await _has_entry(db, order.id, SALE):
        return {"skipped": "not_accrued"}
    ref = f"{order.id}:{event_key}" if event_key else order.id
    if await _has_entry(db, ref, REFUND):
        return {"skipped": "already_refunded"}

    base = settlement_base_cents(order)
    back_so_far, fee_back_so_far = await _reversed_so_far(db, seller, order.id)
    remaining_base = max(0, base - back_so_far)

    if goods_cents is not None:
        back_base = min(max(0, int(goods_cents)), remaining_base)
    else:
        # 同样避开浮点与银行家舍入（B3-2）：先乘后除，一次整数半值进位。
        # 原来的 int(round(base * (refunded/total))) 连做两次浮点运算，
        # 大额订单上会积累出可见的分差。
        total = max(1, int(order.total_cents or 0))
        capped = min(int(refunded_cents), total)
        back_base = min(_round_div(base * capped, total), remaining_base)

    # 钱已退满 → 商品净额必须冲平，否则舍入残渣长期挂在可提现余额里
    order_total = int(order.total_cents or 0)
    if order_total and int(order.refunded_cents or 0) >= order_total:
        back_base = remaining_base

    rate = await _accrued_rate_bps(db, seller, order.id)
    if rate is None:
        shop = await _seller_shop(db, seller)
        rate = int(shop.commission_rate_bps or 0) if shop else 0
    rate = int(rate)

    # 抽成按「累计应返还 − 已返还」算，逐笔舍入不会累积偏差。
    # total_fee 取台账**实录**而非重算（B3-2）：舍入约定改过之后，重算值会与
    # 当初真正计提的那一笔差一分，冲不平的差额永远挂在可提现余额里。
    total_fee = await _accrued_fee_cents(db, seller, order.id)
    if total_fee is None:
        total_fee = commission_cents(base, rate)
    target_fee_back = min(commission_cents(back_so_far + back_base, rate),
                          total_fee)
    back_fee = max(0, target_fee_back - fee_back_so_far)

    if back_base <= 0 and back_fee <= 0:
        return {"skipped": "nothing_left_to_reverse"}

    pct = (back_so_far + back_base) / base * 100 if base else 0
    fx = _order_fx(order)      # 与入账同一个快照汇率，否则冲不平
    db.add(SellerLedgerEntry(
        tenant_id=seller, entry_type=REFUND, ref_id=ref,
        order_no=order.order_no, amount_cents=-back_base,
        currency=order.currency, commission_rate_bps=rate,
        memo=f"退款冲回（累计 {pct:.0f}%）", **_usd_fields(-back_base, fx)))
    if back_fee:
        db.add(SellerLedgerEntry(
            tenant_id=seller, entry_type=COMMISSION_REFUND, ref_id=ref,
            order_no=order.order_no, amount_cents=back_fee,
            currency=order.currency, commission_rate_bps=rate,
            memo="退款返还平台抽成", **_usd_fields(back_fee, fx)))
    await db.flush()
    return {"refund_base_cents": back_base, "commission_back_cents": back_fee}


async def seller_balance(db, tenant_id: str) -> dict:
    """商家结算总览：可提现余额 + 累计销售/抽成/退款/已提现。

    ⚠️ **``balance_cents`` 是按面值相加的**（历史行为，不改）。商家只有一种
    结算币时它就是对的；有多种时，把欧元和美元直接相加得出的数字没有意义。
    B5-3 不静默改写这个口径——那会直接改变商家看到的可提现金额——而是把真相
    显式暴露出来：``currencies`` 给出逐币种明细，``mixed_currency`` 标出这笔
    余额不可直接解读，``balance_usd_cents`` 给出按**下单时锁定汇率**折算的
    美元合计（任一流水缺快照则为 None，不用当前汇率凑数）。
    """
    rows = (await db.execute(
        select(SellerLedgerEntry.entry_type,
               func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
        .where(SellerLedgerEntry.tenant_id == tenant_id)
        .group_by(SellerLedgerEntry.entry_type))).all()
    by_type = {t: int(v or 0) for t, v in rows}
    balance = sum(by_type.values())
    by_currency, balance_usd = await _balance_by_currency(db, tenant_id)
    pending = int(await db.scalar(
        select(func.coalesce(func.sum(SellerPayout.amount_cents), 0)).where(
            SellerPayout.tenant_id == tenant_id,
            SellerPayout.status == "requested")) or 0)
    paid_out = int(await db.scalar(
        select(func.coalesce(func.sum(SellerPayout.amount_cents), 0)).where(
            SellerPayout.tenant_id == tenant_id,
            SellerPayout.status == "paid")) or 0)
    pending_rows = (await db.execute(
        select(SellerPayout.currency,
               func.coalesce(func.sum(SellerPayout.amount_cents), 0))
        .where(SellerPayout.tenant_id == tenant_id,
               SellerPayout.status == "requested")
        .group_by(SellerPayout.currency))).all()
    paid_rows = (await db.execute(
        select(SellerPayout.currency,
               func.coalesce(func.sum(SellerPayout.amount_cents), 0))
        .where(SellerPayout.tenant_id == tenant_id,
               SellerPayout.status == "paid")
        .group_by(SellerPayout.currency))).all()
    pending_by_currency = {
        str(code or "USD").upper(): int(amount or 0)
        for code, amount in pending_rows}
    paid_by_currency = {
        str(code or "USD").upper(): int(amount or 0)
        for code, amount in paid_rows}
    return {
        "balance_cents": balance,                       # 可提现（已扣冻结）
        "sales_cents": by_type.get(SALE, 0),
        "commission_cents": -by_type.get(COMMISSION, 0),
        "refund_cents": -by_type.get(REFUND, 0),
        "commission_refund_cents": by_type.get(COMMISSION_REFUND, 0),
        "payout_pending_cents": pending,                # 提现审核中（已冻结）
        "payout_paid_cents": paid_out,
        "payout_pending_by_currency": pending_by_currency,
        "payout_paid_by_currency": paid_by_currency,
        # 以下三个是 B5-3 新增的诚实字段，既有键的语义一个没动
        "currencies": by_currency,                      # {币种: 面值合计}
        # Explicit name for callers that need to make a payout decision.  The
        # legacy balance_cents remains for single-currency clients and is not
        # used by request_payout when more than one currency is present.
        "available_by_currency": by_currency,
        "mixed_currency": len(by_currency) > 1,
        "balance_usd_cents": balance_usd,               # None = 有流水缺快照
    }


async def _balance_by_currency(db, tenant_id: str) -> tuple[dict, int | None]:
    """逐币种面值合计，以及按快照汇率折算的美元合计。

    美元合计只在**每一条流水都有汇率快照**时才给得出。缺一条就返回 None：
    用当前汇率给存量流水补一个数，会让一个半真半假的合计看起来像精确值——
    而它恰恰会被用来判断能提现多少。
    """
    rows = (await db.execute(
        select(SellerLedgerEntry.currency,
               func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0),
               func.coalesce(func.sum(SellerLedgerEntry.usd_amount_cents), 0),
               func.count())
        .where(SellerLedgerEntry.tenant_id == tenant_id)
        .group_by(SellerLedgerEntry.currency))).all()
    by_currency: dict[str, int] = {}
    usd_total, complete = 0, True
    for cur, amount, usd, _n in rows:
        code = (cur or "USD").upper()
        by_currency[code] = by_currency.get(code, 0) + int(amount or 0)
        if code == "USD":
            usd_total += int(amount or 0)
            continue
        usd_total += int(usd or 0)
    missing = await db.scalar(
        select(func.count()).where(
            SellerLedgerEntry.tenant_id == tenant_id,
            SellerLedgerEntry.currency != "USD",
            SellerLedgerEntry.usd_amount_cents == 0,
            SellerLedgerEntry.amount_cents != 0))
    complete = not int(missing or 0)
    return by_currency, (usd_total if complete else None)


async def request_payout(db, tenant_id: str, amount_cents: int,
                         method: str = "bank", account_info: str = "",
                         note: str = "", currency: str = "") -> SellerPayout:
    """提现申请：按币种校验余额后建单并写负向流水冻结。

    The historical API omitted currency and remains valid when exactly one
    currency has a positive balance.  Once a seller has balances in multiple
    currencies, an explicit ISO-4217 code is mandatory; face values in EUR and
    USD are never added to authorize a withdrawal.
    """
    from fastapi import HTTPException
    if amount_cents <= 0:
        raise HTTPException(400, "amount must be positive")
    selected_currency = (currency or "").strip().upper()
    if selected_currency and not re.fullmatch(r"[A-Z]{3}", selected_currency):
        raise HTTPException(400, "currency must be a 3-letter ISO code")
    # Serialize withdrawals for this seller before reading the balance.  A
    # payout freezes funds by appending a negative ledger entry; without this
    # lock two concurrent requests could both authorize against the same sale
    # rows and overdraw the currency bucket.  A seller with no ledger rows has
    # no positive balance and therefore cannot pass the check below.
    await db.execute(select(SellerLedgerEntry.id).where(
        SellerLedgerEntry.tenant_id == tenant_id).with_for_update())
    bal = await seller_balance(db, tenant_id)
    available = {
        str(code).upper(): int(value or 0)
        for code, value in (bal.get("available_by_currency") or {}).items()
        if int(value or 0) > 0
    }
    if not selected_currency:
        if len(available) > 1:
            raise HTTPException(
                400, "currency is required when multiple currencies have balances")
        selected_currency = next(iter(available), "USD")
    currency_balance = int(available.get(selected_currency, 0))
    if amount_cents > currency_balance:
        raise HTTPException(
            400, f"amount exceeds available balance for {selected_currency}")
    payout = SellerPayout(tenant_id=tenant_id, amount_cents=amount_cents,
                          currency=selected_currency, method=method,
                          account_info=account_info,
                          seller_note=note, status="requested")
    db.add(payout)
    await db.flush()
    db.add(SellerLedgerEntry(
        tenant_id=tenant_id, entry_type=PAYOUT, ref_id=payout.id,
        amount_cents=-amount_cents, currency=selected_currency,
        memo="提现申请冻结"))
    await db.flush()
    return payout


async def _payout_with_retry(gw, **kw) -> "object":
    """调用支付通道打款，瞬时失败时按指数退避重试（最多 PAYOUT_MAX_RETRIES 次）。

    重试只在异常或网关返回失败时触发；明确成功即返回。沙箱桩恒成功，不触发重试。
    """
    import asyncio

    last = None
    for attempt in range(settings.PAYOUT_MAX_RETRIES + 1):
        try:
            res = await gw.payout(**kw)
        except Exception as ex:  # 网关实现抛异常按失败处理
            log.warning("payout gateway raised (attempt %d): %s", attempt, ex)
            res = type("R", (), {"success": False, "provider": gw.provider,
                                 "error": str(ex), "transaction_id": "",
                                 "raw": {}})()
        if not hasattr(res, "success"):
            res = type("R", (), {
                "success": False, "provider": getattr(gw, "provider", "unknown"),
                "error": "gateway returned an invalid response",
                "transaction_id": "", "raw": {},
            })()
        if res.success and str(res.transaction_id or "").strip():
            return res
        if res.success:
            # A successful response without a provider reference cannot be
            # reconciled safely. Retry it under the same fail-closed rule.
            res.success = False
            res.error = res.error or "gateway returned no transaction id"
        last = res
        if attempt < settings.PAYOUT_MAX_RETRIES:
            await asyncio.sleep(settings.PAYOUT_RETRY_BACKOFF * (2 ** attempt))
    return last


async def apply_payout_webhook(db, external_ref: str, status: str,
                               note: str = "") -> SellerPayout | None:
    """支付机构异步回调：按 external_ref 更新提现单状态。

    - status=paid：标记 paid（已出金确认），补 settled_at
    - status=failed/rejected：保持 requested（钱没出去），记录失败，留人工重试
    返回被更新的 payout；找不到对应单返回 None。
    """
    payout = await db.scalar(select(SellerPayout).where(
        SellerPayout.external_ref == external_ref))
    if not payout:
        return None
    if status == "paid" and payout.status != "paid":
        payout.status = "paid"
        payout.settled_at = payout.settled_at or datetime.utcnow()
    elif status in ("failed", "rejected") and payout.status == "requested":
        payout.admin_note = (
            f"{payout.admin_note} | 通道回调失败: {note}"[:255]
        )
    await db.flush()
    return payout


async def settle_payout(db, payout: SellerPayout, approve: bool,
                        admin_note: str = "") -> SellerPayout:
    """平台处理提现：打款确认（金额已冻结，不再动账）或驳回（写反向流水）。

    打款确认(approve)时调用支付通道网关（带重试）：成功→标记 paid 并写 external_ref；
    失败→保持 requested、记录错误，留给人工重试（钱没出去就不改状态）。
    沙箱/桩默认成功，不真实出金。
    """
    from datetime import datetime

    from fastapi import HTTPException
    if payout.status != "requested":
        raise HTTPException(409, f"payout already {payout.status}")
    payout.admin_note = admin_note[:255]
    payout.settled_at = datetime.utcnow()
    if approve:
        from MAPstore.backend.platform_services.payout_gateway import get_payout_gateway
        gw = get_payout_gateway()
        res = await _payout_with_retry(
            gw, amount_cents=payout.amount_cents, currency=payout.currency,
            method=payout.method, account_info=payout.account_info,
            payout_id=payout.id, tenant_id=payout.tenant_id)
        # A gateway success without an immutable provider reference is
        # ambiguous: marking the payout paid would make reconciliation and
        # retry safety impossible.  Treat it as a failure and keep the amount
        # requested/frozen until a real transfer id is available.
        if res.success and str(res.transaction_id or "").strip():
            payout.external_ref = res.transaction_id
            if res.transfer_status == "paid":
                payout.status = "paid"
            else:
                # Request acceptance is not settlement confirmation.  Keep
                # the amount frozen in ``requested`` until a signed provider
                # callback confirms the terminal paid state.
                payout.status = "requested"
                payout.settled_at = None
                payout.admin_note = (
                    f"{payout.admin_note} | 打款已提交[{res.provider}]，等待通道确认"
                )[:255]
        else:
            # 真实通道失败：保持 requested，记录错误，人工重试
            payout.status = "requested"
            payout.settled_at = None
            error = res.error or "gateway returned no transaction id"
            payout.admin_note = (
                f"{payout.admin_note} | 打款失败[{res.provider}]: {error}"
            )[:255]
            log.warning("payout %s gateway failed: %s", payout.id, error)
            await db.flush()
            return payout
    else:
        payout.status = "rejected"
        db.add(SellerLedgerEntry(
            tenant_id=payout.tenant_id, entry_type=PAYOUT_REVERSAL,
            ref_id=payout.id, amount_cents=payout.amount_cents,
            currency=payout.currency,
            memo="提现被驳回，冻结金额退回"))
    await db.flush()
    return payout


# 收入报表明细字段（与台账 entry_type 对应）
_REPORT_FIELDS = ("sales", "commission", "refund",
                 "commission_refund", "payout", "payout_reversal")
_ENTRY_TO_FIELD = {
    SALE: "sales",
    COMMISSION: "commission",
    REFUND: "refund",
    COMMISSION_REFUND: "commission_refund",
    PAYOUT: "payout",
    PAYOUT_REVERSAL: "payout_reversal",
}


def _zero_bucket() -> dict[str, int]:
    return {f: 0 for f in _REPORT_FIELDS}


async def income_report(db, tenant_id: str, period: str = "month",
                        from_date: str | None = None,
                        to_date: str | None = None,
                        preset: str | None = None,
                        currency: str | None = None,
                        limit: int | None = None,
                        offset: int = 0) -> dict:
    """商家收入报表：按周期（月/日）SQL 聚合台账，列出售额/抽成/退款/提现与净收入。

    性能：单条 GROUP BY 聚合（替代逐条内存分桶），大租户下 O(聚合后桶数) 而非 O(流水数)。
    增强：preset(7d/30d/90d/quarter) 时间预设、currency 过滤、limit/offset 分页。

    返回 {"rows":[{period, *_cents(正数=量级, net 为带符号合计),
                   net_rate(净收入/销售额), commission_rate(抽成/销售额)}],
           "totals":{...}, "currency": str, "preset": str|null}。
    period 桶键：month→YYYY-MM，day→YYYY-MM-DD。
    """
    def _parse(d: str) -> datetime:
        return datetime.fromisoformat(d) if "T" in d \
            else datetime.fromisoformat(d + "T00:00:00")

    # 预设优先；显式 from_date 覆盖预设
    pf = _preset_from_date(preset)
    f = _parse(from_date) if from_date else pf

    dialect = db.bind.dialect.name
    pexpr = _period_expr(dialect, period).label("p")
    stmt = (select(pexpr, SellerLedgerEntry.entry_type,
                   func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0)
                   .label("s"))
            .where(SellerLedgerEntry.tenant_id == tenant_id))
    if currency:
        stmt = stmt.where(SellerLedgerEntry.currency == currency)
    if f:
        stmt = stmt.where(SellerLedgerEntry.created_at >= f)
    if to_date:
        stmt = stmt.where(SellerLedgerEntry.created_at <= _parse(to_date))
    stmt = stmt.group_by("p", SellerLedgerEntry.entry_type)
    agg = (await db.execute(stmt)).all()

    buckets: dict[str, dict[str, int]] = {}
    for period_key, etype, amt in agg:
        b = buckets.setdefault(period_key, _zero_bucket())
        field = _ENTRY_TO_FIELD.get(etype)
        if field:
            b[field] += int(amt or 0)

    rows: list[dict] = []
    tot = _zero_bucket()
    for key in sorted(buckets):
        b = buckets[key]
        for fd in _REPORT_FIELDS:
            tot[fd] += b[fd]
        sales = abs(b["sales"])
        net = sum(b.values())
        rows.append({
            "period": key,
            "sales_cents": sales,
            "commission_cents": abs(b["commission"]),
            "refund_cents": abs(b["refund"]),
            "commission_refund_cents": abs(b["commission_refund"]),
            "payout_cents": abs(b["payout"]),
            "payout_reversal_cents": abs(b["payout_reversal"]),
            "net_cents": net,
            "net_rate": round(net / sales, 4) if sales else 0.0,
            "commission_rate": round(abs(b["commission"]) / sales, 4)
            if sales else 0.0,
        })

    # 分页（按月桶数少，按日长区间可切页）
    total_buckets = len(rows)
    if limit is not None:
        rows = rows[offset:offset + limit]

    cur = currency or (await db.scalar(
        select(SellerLedgerEntry.currency)
        .where(SellerLedgerEntry.tenant_id == tenant_id).limit(1))) or "USD"
    tsales = abs(tot["sales"])
    totals = {fd + "_cents": abs(tot[fd]) for fd in _REPORT_FIELDS}
    totals["net_cents"] = sum(tot.values())
    totals["net_rate"] = round(totals["net_cents"] / tsales, 4) if tsales else 0.0
    totals["commission_rate"] = round(
        totals["commission_cents"] / tsales, 4) if tsales else 0.0
    return {"rows": rows, "totals": totals, "currency": cur,
            "preset": preset, "total_buckets": total_buckets}
