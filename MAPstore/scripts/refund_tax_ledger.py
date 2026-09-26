"""Commerce-owned, read-only refund tax evidence report.

This CLI must never open Thor's platform database or infer historical tax
credits from orders that did not record ``refunded_tax_cents``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import json
import sys
from datetime import date, datetime, time

from sqlalchemy import bindparam, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine


class RefundLedgerError(RuntimeError):
    """A missing authority or ambiguous accounting result blocks the report."""


def _postgres_url(value: str) -> URL:
    try:
        parsed = make_url(value)
    except (ArgumentError, TypeError, ValueError) as exc:
        raise RefundLedgerError("dedicated Order ledger database configuration is invalid") from exc
    if (parsed.drivername != "postgresql+asyncpg" or not parsed.host
            or not parsed.database or not parsed.username or not parsed.password):
        raise RefundLedgerError("dedicated Order ledger database configuration is invalid")
    return parsed


def _target(url: URL) -> tuple[str, int, str]:
    return ((url.host or "").casefold(), url.port or 5432, url.database or "")


def ledger_database_url() -> str:
    """Require a separate read credential aimed at the Order physical DB."""
    order = _postgres_url(os.environ.get("ORDER_DATABASE_URL", ""))
    raw = os.environ.get("COMMERCE_REFUND_LEDGER_DATABASE_URL", "")
    ledger = _postgres_url(raw)
    if (_target(ledger) != _target(order)
            or ledger.username == order.username):
        raise RefundLedgerError("ledger reader must be distinct from Order runtime")
    platform_raw = os.environ.get("DATABASE_URL", "")
    if platform_raw:
        try:
            platform = make_url(platform_raw)
        except (ArgumentError, TypeError, ValueError) as exc:
            raise RefundLedgerError("platform database configuration is invalid") from exc
        if platform.drivername.startswith("postgresql") and _target(platform) == _target(order):
            raise RefundLedgerError("Order ledger target overlaps platform database")
    return raw


_REFUNDED_STATES = (
    "paid", "shipped", "delivered", "refunded", "partially_refunded",
    "completed",
)


def _date_bound(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.combine(date.fromisoformat(value), time.min)
    except ValueError as exc:
        raise RefundLedgerError(f"{field} must be a YYYY-MM-DD date") from exc


async def _collect_from_connection(
        db: AsyncConnection, *, since: str | None = None,
        until: str | None = None, limit: int | None = None) -> list[dict]:
    """Select only Order facts; no ORM registration or platform connection."""
    lower = _date_bound(since, "since")
    upper = _date_bound(until, "until")
    if lower and upper and lower >= upper:
        raise RefundLedgerError("until must be after since")
    if limit is not None and limit < 1:
        raise RefundLedgerError("limit must be positive")
    sql = """SELECT order_no, address, currency, status, incoterm,
                 tax_rate_bps, refunded_cents, refunded_tax_cents, tax_cents,
                 duty_cents, created_at
             FROM orders
             WHERE status IN :states AND refunded_cents > 0"""
    params: dict = {"states": _REFUNDED_STATES}
    if lower is not None:
        sql += " AND created_at >= :since"
        params["since"] = lower
    if upper is not None:
        sql += " AND created_at < :until"
        params["until"] = upper
    sql += " ORDER BY created_at DESC"
    if limit is not None:
        sql += " LIMIT :limit"
        params["limit"] = limit
    query = text(sql).bindparams(bindparam("states", expanding=True))
    rows: list[dict] = []
    for row in (await db.execute(query, params)).mappings():
        address = row["address"] or {}
        if isinstance(address, (str, bytes)):
            try:
                address = json.loads(address)
            except (TypeError, ValueError) as exc:
                raise RefundLedgerError("order address is not valid JSON") from exc
        if not isinstance(address, dict):
            raise RefundLedgerError("order address is not an object")
        created_at = row["created_at"]
        rows.append({
            "order_no": row["order_no"],
            "country": str(address.get("country", "")).upper(),
            "currency": row["currency"],
            "status": row["status"],
            "incoterm": (row["incoterm"] or "DDP").upper(),
            "rate_bps": int(row["tax_rate_bps"] or 0),
            "refunded": int(row["refunded_cents"] or 0),
            "creditable_tax": int(row["refunded_tax_cents"] or 0),
            "tax_collected": int(row["tax_cents"] or 0),
            "duty_unrefunded": int(row["duty_cents"] or 0),
            "created_at": created_at.isoformat() if isinstance(created_at, datetime)
            else str(created_at or ""),
        })
    return rows


async def _collect(since: str | None, until: str | None,
                   limit: int | None) -> list[dict]:
    url = ledger_database_url()
    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with engine.connect() as db:
            transaction = await db.begin()
            try:
                await db.execute(text("SET TRANSACTION READ ONLY"))
                return await _collect_from_connection(
                    db, since=since, until=until, limit=limit)
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


def summarize(rows: list[dict]) -> dict:
    """Group by destination country, refusing to add unlike currencies."""
    by_country: dict[str, dict] = {}
    for row in rows:
        country = row["country"] or "(未填)"
        bucket = by_country.setdefault(
            country, {"orders": 0, "refunded": 0, "tax": 0, "duty": 0,
                      "currency": row["currency"]})
        if bucket["currency"] != row["currency"]:
            raise RefundLedgerError(
                f"mixed currencies for country {country}; use per-order JSON evidence")
        bucket["orders"] += 1
        bucket["refunded"] += row["refunded"]
        bucket["tax"] += row["creditable_tax"]
        bucket["duty"] += row["duty_unrefunded"]
    return by_country


def missing_tax_record(rows: list[dict]) -> list[dict]:
    """Do not invent tax credits for pre-ledger or bypassed refunds."""
    return [row for row in rows
            if row["creditable_tax"] == 0 and row["tax_collected"] > 0
            and row["incoterm"] == "DDP"]


def _report(rows: list[dict]) -> None:
    if not rows:
        print("[ok] 期间内没有发生退款。")
        return
    currencies = {row["currency"] for row in rows}
    if len(currencies) != 1:
        raise RefundLedgerError("mixed currencies in report; use per-order JSON evidence")
    by_country = summarize(rows)
    currency = currencies.pop()
    print(f"\n退款订单：{len(rows)} 笔，涉及 {len(by_country)} 个目的国（{currency}）\n")
    print(f"{'国家':<10} {'订单数':>7} {'已退金额(分)':>14} "
          f"{'应冲减销项税(分)':>18} {'未退关税(分)':>14} 币种")
    print("-" * 82)
    for country, bucket in sorted(by_country.items(), key=lambda pair: -pair[1]["tax"]):
        print(f"{country:<10} {bucket['orders']:>7} {bucket['refunded']:>14} "
              f"{bucket['tax']:>18} {bucket['duty']:>14} {bucket['currency']}")
    total_refund = sum(row["refunded"] for row in rows)
    total_tax = sum(row["creditable_tax"] for row in rows)
    total_duty = sum(row["duty_unrefunded"] for row in rows)
    print("-" * 82)
    print(f"{'合计':<10} {len(rows):>7} {total_refund:>14} "
          f"{total_tax:>18} {total_duty:>14} {currency}")
    no_record = missing_tax_record(rows)
    if no_record:
        print(f"\n⚠️ {len(no_record)} 笔订单代收了税、退了款，却没有退税记录。")
        print("   不得按当前口径推算或补录历史退款税额；需另行核对原始凭据。")
        for row in no_record[:5]:
            print(f"     · {row['order_no']}  {row['country']}  "
                  f"已退 {row['refunded']}  代收税 {row['tax_collected']}")
        if len(no_record) > 5:
            print(f"     · …… 另有 {len(no_record) - 5} 笔")
    if total_duty:
        print(f"\n关税敞口：{total_duty} 分（未退关税；仅统计，不主张冲回）。")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Commerce 退款税务台账（只读；仅使用 Order 独立读取凭据）")
    parser.add_argument("--since", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--until", help="截止日期 YYYY-MM-DD（不含）")
    parser.add_argument("--limit", type=int, help="最多扫描多少笔订单")
    parser.add_argument("--json", action="store_true", help="输出逐单 JSON 凭据")
    args = parser.parse_args()
    try:
        lower = _date_bound(args.since, "since")
        upper = _date_bound(args.until, "until")
        if lower and upper and lower >= upper:
            raise RefundLedgerError("until must be after since")
        if args.limit is not None and args.limit < 1:
            raise RefundLedgerError("limit must be positive")
        rows = asyncio.run(_collect(args.since, args.until, args.limit))
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            _report(rows)
    except RefundLedgerError as exc:
        print(f"refund ledger: {exc}", file=sys.stderr)
        return 2
    except (SQLAlchemyError, OSError):
        print("refund ledger: Order read database unavailable", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
