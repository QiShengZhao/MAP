#!/usr/bin/env python
"""二期批次 B · B0-1 止血：含税报价订单的 VAT 敞口报表。

``TaxRule.price_includes_tax=True`` 的本意是「标价已含税」，下单侧因此不往应付
金额上加税，只从价里倒推出税额记进 ``orders.tax_cents``。但前台
（services/shop_catalog/）**全文不查 TaxRule**，展示的是净价——买家看到什么付
什么，平台实收 = 净价。

漏在结算：``settlement_base_cents`` 取 ``subtotal - discount``，是**含 VAT 的
全额**，商家照全额入账；而这笔价内税平台仍要向税务申报缴纳。于是每笔含税订单
平台都替卖家垫了一次 VAT。

改展示是 B4、改结算口径要先有存量损失面——**这张报表就是那个损失面**
（docs/phase2/batchB-plan.md §2 B0-1：「必须先知道漏了多少」）。

**只读**：不写任何表，不改任何金额。

判定不依赖当前税规配置（配置可能已被改过），而是从订单行自身反推：
``incoterm=DDP`` 且 ``tax_cents>0`` 且税额没有进应付金额。

用法::

    python scripts/inclusive_tax_exposure_report.py
    python scripts/inclusive_tax_exposure_report.py --since 2026-01-01
    python scripts/inclusive_tax_exposure_report.py --json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 已取消/未支付的订单没有实际资金流，不计入敞口
_MONEY_STATES = ("paid", "shipped", "delivered", "refunded", "completed")


def is_inclusive_ddp_order(*, incoterm: str, tax_cents: int,
                           subtotal_cents: int, shipping_fee_cents: int,
                           discount_cents: int, duty_cents: int,
                           total_cents: int) -> bool:
    """这笔订单是否「算了税但没向买家多收」，即价内税模式。

    直接读税规配置不可靠——规则可能在下单之后被改过。改从订单快照反推：
    应付金额里没有税额的位置，税就是从商品价里倒推出来的。

    DDU 排除在外：那种模式下税由承运商在派送时向买家收，平台既不代收也不
    申报，不构成平台敞口。
    """
    if (incoterm or "DDP").upper() != "DDP" or int(tax_cents or 0) <= 0:
        return False
    without_tax = (int(subtotal_cents or 0) + int(shipping_fee_cents or 0)
                   - int(discount_cents or 0) + int(duty_cents or 0))
    return int(total_cents or 0) == without_tax


async def _collect(since: str | None, limit: int | None) -> list[dict]:
    from sqlalchemy import select

    from app.domain.models import Order
    from app.infra import db as db_mod

    rows: list[dict] = []
    async with db_mod.session_factory() as db:
        stmt = (select(Order).where(Order.status.in_(_MONEY_STATES),
                                    Order.tax_cents > 0)
                .order_by(Order.created_at.desc()))
        if since:
            stmt = stmt.where(Order.created_at >= datetime.fromisoformat(since))
        if limit:
            stmt = stmt.limit(limit)

        for o in await db.scalars(stmt):
            if not is_inclusive_ddp_order(
                    incoterm=o.incoterm, tax_cents=o.tax_cents,
                    subtotal_cents=o.subtotal_cents,
                    shipping_fee_cents=o.shipping_fee_cents,
                    discount_cents=o.discount_cents,
                    duty_cents=o.duty_cents, total_cents=o.total_cents):
                continue
            addr = o.address or {}
            rows.append({
                "order_no": o.order_no,
                "seller": (o.seller_tenant_id or "").strip(),
                "country": str(addr.get("country", "")).upper(),
                "currency": o.currency,
                "status": o.status,
                "rate_bps": int(o.tax_rate_bps or 0),
                "subtotal": int(o.subtotal_cents or 0),
                "discount": int(o.discount_cents or 0),
                # 计入商家结算基数、但属于税务机关的那部分
                "undeducted_vat": int(o.tax_cents or 0),
                "created_at": o.created_at.isoformat() if o.created_at else "",
            })
    return rows


def _report(rows: list[dict]) -> None:
    if not rows:
        print("[ok] 无含税报价订单敞口。")
        return

    by_country: dict[str, dict] = {}
    for r in rows:
        b = by_country.setdefault(r["country"] or "(未填)",
                                  {"orders": 0, "vat": 0, "base": 0,
                                   "currency": r["currency"]})
        b["orders"] += 1
        b["vat"] += r["undeducted_vat"]
        b["base"] += r["subtotal"] - r["discount"]

    print(f"\n含税报价订单：{len(rows)} 笔，涉及 {len(by_country)} 个目的国\n")
    print(f"{'国家':<10} {'订单数':>7} {'未扣除VAT(分)':>15} "
          f"{'结算基数(分)':>15} {'占比':>7} 币种")
    print("-" * 76)
    for cc, b in sorted(by_country.items(), key=lambda kv: -kv[1]["vat"]):
        pct = b["vat"] / b["base"] * 100 if b["base"] else 0
        print(f"{cc:<10} {b['orders']:>7} {b['vat']:>15} "
              f"{b['base']:>15} {pct:>6.1f}% {b['currency']}")

    total_vat = sum(r["undeducted_vat"] for r in rows)
    total_base = sum(r["subtotal"] - r["discount"] for r in rows)
    print("-" * 76)
    pct = total_vat / total_base * 100 if total_base else 0
    print(f"{'合计':<10} {len(rows):>7} {total_vat:>15} "
          f"{total_base:>15} {pct:>6.1f}%")
    print("\n「未扣除VAT」= 已计入商家结算基数、但平台仍需向税务申报缴纳的价内税，"
          "今天由平台垫付。")
    print("修法两条路，B0 阶段都不做，先量损失面：")
    print("  · B4 前台改为展示含税价（EU B2C 合规要求），买家多付，平台不再垫；")
    print("  · 或结算基数改为扣除价内税，由卖家承担——这会改变商家的收入预期，")
    print("    必须先通知商家并给过渡期，不能静默切换。")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="B0-1 含税报价订单的 VAT 敞口报表（只读）")
    ap.add_argument("--since", default=None, help="起始日期 YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=None, help="最多扫描多少笔订单")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    rows = asyncio.run(_collect(args.since, args.limit))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        _report(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
