#!/usr/bin/env python
"""二期批次 B · B0-4 上线前置：分账冲回口径变更的存量差异报表。

**这个脚本必须在 B0-4 上线前跑一遍**（docs/phase2/batchB-plan.md §5）。
改动本身只改变「今后」的冲回算法，但存量台账是按旧口径记的：旧算法把 RMA
的纯商品退款当成「占订单总额的比例」切一刀，含税订单因此长期少冲回。不先
量出这笔差额，就无法回答两个上线必答题：

1. 有多少商家的可提现余额里含着不该有的钱（要不要追补冲账）；
2. 追补会不会把某个商家的余额打成负数（已经提现走的部分追不回来）。

**只读**：本脚本不写任何表。追补冲账是另一个动作，要拿这份报表人工确认。

用法::

    python scripts/settlement_variance_report.py                # 表格
    python scripts/settlement_variance_report.py --json         # 机器可读
    python scripts/settlement_variance_report.py --limit 500    # 限量抽查
    python scripts/settlement_variance_report.py --seller t-001 # 只看一个商家
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def recompute_reversal(*, subtotal_cents: int, discount_cents: int,
                       total_cents: int, refunded_cents: int,
                       rate_bps: int, rma_goods_cents: int | None
                       ) -> tuple[int, int, int, int]:
    """按新旧两套口径各算一遍应冲回额。

    返回 (旧商品冲回, 旧抽成返还, 新商品冲回, 新抽成返还)，均为非负分。

    旧口径：``base × 退款额 / total_cents``。分子是实退金额（含税含运），
    分母含税含运，而 base 不含——只有整单全退时两边才对得上。
    新口径：知道商品构成（RMA）就按商品净额冲，否则仍按比例；钱退满时冲平。
    """
    base = max(0, int(subtotal_cents or 0) - int(discount_cents or 0))
    total = max(1, int(total_cents or 0))
    refunded = max(0, int(refunded_cents or 0))
    rate = max(0, int(rate_bps or 0))

    def fee(amount: int) -> int:
        if amount <= 0 or rate <= 0:
            return 0
        return min(amount, int(round(amount * rate / 10000)))

    ratio = min(1.0, refunded / total)
    old_back = int(round(base * ratio))
    old_fee = fee(old_back)

    if refunded >= int(total_cents or 0) > 0:
        new_back = base                       # 钱退满 → 商品净额冲平
    elif rma_goods_cents is not None:
        new_back = min(max(0, int(rma_goods_cents)), base)
    else:
        new_back = min(old_back, base)
    return old_back, old_fee, new_back, fee(new_back)


async def _collect(seller: str | None, limit: int | None) -> list[dict]:
    from sqlalchemy import func, select

    from MAPstore.backend.domain.commerce_order_models import Order, ReturnRequest, SellerLedgerEntry
    from thor_platform import db as db_mod
    from MAPstore.backend.platform_services.shop_settlement import (COMMISSION_REFUND,
                                                       REFUND, SALE)

    rows: list[dict] = []
    async with db_mod.session_factory() as db:
        stmt = (select(Order)
                .where(Order.refunded_cents > 0, Order.seller_tenant_id != "")
                .order_by(Order.created_at.desc()))
        if seller:
            stmt = stmt.where(Order.seller_tenant_id == seller)
        if limit:
            stmt = stmt.limit(limit)
        orders = list(await db.scalars(stmt))

        for o in orders:
            st = (o.seller_tenant_id or "").strip()
            # 未计提过的订单不在结算体系内（平台自营等），无差额可言
            sale = await db.scalar(select(SellerLedgerEntry).where(
                SellerLedgerEntry.tenant_id == st,
                SellerLedgerEntry.ref_id == o.id,
                SellerLedgerEntry.entry_type == SALE))
            if sale is None:
                continue

            agg = (await db.execute(
                select(SellerLedgerEntry.entry_type,
                       func.coalesce(func.sum(SellerLedgerEntry.amount_cents), 0))
                .where(SellerLedgerEntry.tenant_id == st,
                       SellerLedgerEntry.entry_type.in_(
                           (REFUND, COMMISSION_REFUND)),
                       SellerLedgerEntry.ref_id.like(f"{o.id}%"))
                .group_by(SellerLedgerEntry.entry_type))).all()
            by_type = {t: int(v or 0) for t, v in agg}
            actual_back = -by_type.get(REFUND, 0)
            actual_fee = by_type.get(COMMISSION_REFUND, 0)

            # 该订单是否走过 RMA（走过则新口径按纯商品额冲回）
            rma = await db.scalar(
                select(func.coalesce(
                    func.sum(ReturnRequest.refund_amount_cents), 0))
                .where(ReturnRequest.order_id == o.id,
                       ReturnRequest.status == "refunded"))
            rma_goods = int(rma) if rma else None

            _, _, new_back, new_fee = recompute_reversal(
                subtotal_cents=o.subtotal_cents,
                discount_cents=o.discount_cents,
                total_cents=o.total_cents, refunded_cents=o.refunded_cents,
                rate_bps=int(sale.commission_rate_bps or 0),
                rma_goods_cents=rma_goods)

            # 净额差 = 应冲回净额 − 实际冲回净额（正数 = 商家账上多了钱）
            delta = (new_back - new_fee) - (actual_back - actual_fee)
            if delta == 0:
                continue
            rows.append({
                "order_no": o.order_no, "seller": st, "currency": o.currency,
                "subtotal": int(o.subtotal_cents or 0),
                "discount": int(o.discount_cents or 0),
                "total": int(o.total_cents or 0),
                "refunded": int(o.refunded_cents or 0),
                "rma_goods": rma_goods,
                "actual_back": actual_back, "actual_fee_back": actual_fee,
                "correct_back": new_back, "correct_fee_back": new_fee,
                "delta_net": delta,
            })
    return rows


def _report(rows: list[dict]) -> None:
    if not rows:
        print("[ok] 无差异：存量台账与新口径一致，可直接上线。")
        return

    by_seller: dict[str, dict] = {}
    for r in rows:
        b = by_seller.setdefault(r["seller"], {"orders": 0, "delta": 0,
                                               "currency": r["currency"]})
        b["orders"] += 1
        b["delta"] += r["delta_net"]

    print(f"\n受影响订单：{len(rows)} 笔，涉及商家 {len(by_seller)} 个\n")
    print(f"{'商家':<38} {'订单数':>6} {'净额差(分)':>12} 币种")
    print("-" * 72)
    for st, b in sorted(by_seller.items(), key=lambda kv: -abs(kv[1]["delta"])):
        print(f"{st:<38} {b['orders']:>6} {b['delta']:>12} {b['currency']}")

    print("-" * 72)
    print(f"{'合计':<38} {len(rows):>6} "
          f"{sum(r['delta_net'] for r in rows):>12}")
    print("\n净额差为正 = 商家可提现余额里多出的钱（旧口径少冲回）。")
    print("追补冲账前必须逐个商家核对当前余额，避免打成负数——"
          "已提现走的部分追不回来。")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="B0-4 分账冲回口径存量差异报表（只读）")
    ap.add_argument("--seller", default=None, help="只看某个商家租户 id")
    ap.add_argument("--limit", type=int, default=None, help="最多扫描多少笔订单")
    ap.add_argument("--json", action="store_true", help="输出 JSON 便于二次处理")
    args = ap.parse_args()

    rows = asyncio.run(_collect(args.seller, args.limit))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        _report(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
