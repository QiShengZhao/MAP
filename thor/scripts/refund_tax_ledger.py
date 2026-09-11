#!/usr/bin/env python
"""二期批次 B · B3-7：退税台账（应冲减销项税）。

退货连税一起退（B-TAX1 不变量 1）。这么做的前提是**那笔税能在申报时冲掉**——
货退了成交额下降，销项税本就该跟着降。冲减要有凭据，这张表就是凭据：按目的国
汇总「已退给买家、因而应从销项税里冲减」的金额。

没有它，退出去的税在账上查无此项，申报只能按原始销项缴——退税就从「税务冲正」
变成了平台的净损失（docs/phase2/decisions/refund-tax.md §4 差距 3）。

**只读**：不写任何表，不改任何金额，不生成任何凭证编号（贷记单编号与税务系统
对接留批次 E）。

两条口径要点：

1. **只统计有记录的订单。** ``refunded_tax_cents`` 是 0086 迁移新增的列，存量
   订单一律为 0 且不回填——历史退款没留税额拆分，按今天的口径重算等于用新口径
   伪造历史凭据。所以「已退款却没有退税记录」的订单单列成提示，不混进汇总。
2. **duty 敞口只统计不主张。** 关税今天一分不退（B-TAX1 §4 差距 4）。这里把
   ``duty_cents > 0`` 的退款订单量出来，是为了回答「该不该退」——先知道有多大，
   再决定做不做。

用法::

    python scripts/refund_tax_ledger.py
    python scripts/refund_tax_ledger.py --since 2026-08-01 --until 2026-09-01
    python scripts/refund_tax_ledger.py --json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 退过款的订单才谈得上退税；未支付/已取消的没有资金流
_REFUNDED_STATES = ("paid", "shipped", "delivered", "refunded",
                    "partially_refunded", "completed")


async def _collect(since: str | None, until: str | None,
                   limit: int | None) -> list[dict]:
    from sqlalchemy import select

    from MAPstore.backend.domain.commerce_order_models import Order
    from thor_platform import db as db_mod

    rows: list[dict] = []
    async with db_mod.session_factory() as db:
        stmt = (select(Order).where(Order.status.in_(_REFUNDED_STATES),
                                    Order.refunded_cents > 0)
                .order_by(Order.created_at.desc()))
        if since:
            stmt = stmt.where(Order.created_at >= datetime.fromisoformat(since))
        if until:
            stmt = stmt.where(Order.created_at < datetime.fromisoformat(until))
        if limit:
            stmt = stmt.limit(limit)

        for o in await db.scalars(stmt):
            addr = o.address or {}
            rows.append({
                "order_no": o.order_no,
                "country": str(addr.get("country", "")).upper(),
                "currency": o.currency,
                "status": o.status,
                "incoterm": (o.incoterm or "DDP").upper(),
                "rate_bps": int(o.tax_rate_bps or 0),
                "refunded": int(o.refunded_cents or 0),
                # 应从销项税里冲减的部分
                "creditable_tax": int(getattr(o, "refunded_tax_cents", 0) or 0),
                "tax_collected": int(o.tax_cents or 0),
                # 已退款但没退的关税——今天由买家承担（B-TAX1 §4 差距 4）
                "duty_unrefunded": int(o.duty_cents or 0),
                "created_at": o.created_at.isoformat() if o.created_at else "",
            })
    return rows


def summarize(rows: list[dict]) -> dict:
    """按目的国汇总。纯函数，便于单测。"""
    by_country: dict[str, dict] = {}
    for r in rows:
        b = by_country.setdefault(r["country"] or "(未填)",
                                  {"orders": 0, "refunded": 0, "tax": 0,
                                   "duty": 0, "currency": r["currency"]})
        b["orders"] += 1
        b["refunded"] += r["refunded"]
        b["tax"] += r["creditable_tax"]
        b["duty"] += r["duty_unrefunded"]
    return by_country


def missing_tax_record(rows: list[dict]) -> list[dict]:
    """代收了税、退了款，却没有退税记录的订单。

    要么是 0086 之前的存量退款，要么是有人绕过 ``_execute_order_refund`` 直接
    改了 ``refunded_cents``。混进汇总会让「应冲减」被低估却看不出原因。
    """
    return [r for r in rows
            if r["creditable_tax"] == 0 and r["tax_collected"] > 0
            and r["incoterm"] == "DDP"]


def _report(rows: list[dict]) -> None:
    if not rows:
        print("[ok] 期间内没有发生退款。")
        return

    by_country = summarize(rows)
    print(f"\n退款订单：{len(rows)} 笔，涉及 {len(by_country)} 个目的国\n")
    print(f"{'国家':<10} {'订单数':>7} {'已退金额(分)':>14} "
          f"{'应冲减销项税(分)':>18} {'未退关税(分)':>14} 币种")
    print("-" * 82)
    for cc, b in sorted(by_country.items(), key=lambda kv: -kv[1]["tax"]):
        print(f"{cc:<10} {b['orders']:>7} {b['refunded']:>14} "
              f"{b['tax']:>18} {b['duty']:>14} {b['currency']}")

    total_tax = sum(r["creditable_tax"] for r in rows)
    total_refund = sum(r["refunded"] for r in rows)
    total_duty = sum(r["duty_unrefunded"] for r in rows)
    print("-" * 82)
    print(f"{'合计':<10} {len(rows):>7} {total_refund:>14} "
          f"{total_tax:>18} {total_duty:>14}")

    no_record = missing_tax_record(rows)
    if no_record:
        print(f"\n⚠️ {len(no_record)} 笔订单代收了税、退了款，却没有退税记录。")
        print("   多半是 0086 迁移之前的存量退款——历史退款没留税额拆分，")
        print("   **不要按今天的口径重算补录**，那等于用新口径伪造历史凭据。")
        print("   需要追溯的话另出差异报表，由税务口径决定怎么处理。")
        for r in no_record[:5]:
            print(f"     · {r['order_no']}  {r['country']}  "
                  f"已退 {r['refunded']}  代收税 {r['tax_collected']}")
        if len(no_record) > 5:
            print(f"     · …… 另有 {len(no_record) - 5} 笔")

    if total_duty:
        print(f"\n关税敞口：{total_duty} 分（这些退款订单里代收的关税）。")
        print("   今天退货不退关税，这笔钱由买家承担。要不要退是待定项")
        print("   （B-TAX1 §4 差距 4）——先看这个数够不够大。")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="B3-7 退税台账：按目的国汇总应冲减的销项税（只读）")
    ap.add_argument("--since", default=None, help="起始日期 YYYY-MM-DD")
    ap.add_argument("--until", default=None, help="截止日期 YYYY-MM-DD（不含）")
    ap.add_argument("--limit", type=int, default=None, help="最多扫描多少笔订单")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    rows = asyncio.run(_collect(args.since, args.until, args.limit))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        _report(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
