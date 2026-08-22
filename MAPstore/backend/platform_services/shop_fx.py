"""汇率生效期历史（二期批次 B · B5-2）。

``fx_rates`` 是全局一行一币种的**当前值**表，更新即覆盖、旧值销毁。而结算、
对账、跨币种汇总都是事后才发生的——旧值一没，「这笔订单当时按什么汇率入的
账」就永远回答不了，只能拿今天的汇率去解释昨天的账。

这里留生效期历史：每次改汇率封存上一段、开启新一段。订单侧另有
``Order.fx_rate_to_usd`` 快照（B5-1），两者互为印证。

**为什么不放在 ``MAPstore/services/shop_common.py``**：那是 order 域的共享模块，跨库
引用受 ``test_db_boundaries`` 的燃尽清单约束（只减不增）。``fx_rate_history``
属 CATALOG 域，写它要在平台侧做——把新表塞进白名单是把债越背越多。读当前
汇率（``FxRate``）本就在清单里，因此 ``lock_order_fx`` 仍留在 shop_common。
"""
from datetime import datetime

from sqlalchemy import or_, select

from MAPstore.backend.domain.catalog_models import FxRateHistory


async def record_fx_change(db, currency: str, rate: float,
                           source: str = "static") -> bool:
    """汇率变更时封存上一段、开启新一段。返回是否真的变了。

    幂等：汇率没变就不开新段——否则定时任务每跑一遍就多一条无意义的段，
    历史表很快就没法看了。调用方负责 commit。
    """
    cur = (currency or "").upper()
    new_rate = float(rate or 0)
    if not cur or new_rate <= 0:
        return False
    now_ = datetime.utcnow()
    open_seg = await db.scalar(
        select(FxRateHistory)
        .where(FxRateHistory.currency == cur,
               FxRateHistory.effective_to.is_(None))
        .order_by(FxRateHistory.effective_from.desc()))
    if open_seg is not None:
        if float(open_seg.rate_to_usd) == new_rate:
            return False
        open_seg.effective_to = now_
    db.add(FxRateHistory(currency=cur, rate_to_usd=new_rate, source=source,
                         effective_from=now_))
    return True


async def fx_rate_at(db, currency: str, when) -> float | None:
    """查某一时刻生效的汇率；查不到返回 None。

    返回 None 而不是回落到当前值——「查不到」和「当时就是这个值」是两回事，
    混成一个返回值，对账时就会把今天的汇率当成历史事实。
    """
    cur = (currency or "").upper()
    if cur == "USD":
        return 1.0
    return await db.scalar(
        select(FxRateHistory.rate_to_usd)
        .where(FxRateHistory.currency == cur,
               FxRateHistory.effective_from <= when,
               or_(FxRateHistory.effective_to.is_(None),
                   FxRateHistory.effective_to > when))
        .order_by(FxRateHistory.effective_from.desc()))
