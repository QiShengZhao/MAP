"""结算性能基准：播种 N 条台账流水，对 income_report 的 month/day 聚合计时。

验证 SQL GROUP BY 聚合（而非逐条内存分桶）在大租户下的耗时。
用法：python scripts/bench_settlement.py [n=5000]
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from thor.domain.models import Base
from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry
from MAPstore.backend.platform_services.shop_settlement import income_report

TID = "bench-tenant"
TYPES = ["sale", "commission", "refund", "commission_refund", "payout",
         "payout_reversal"]
AMTS = [10000, -1000, -500, 500, -8000, 8000]


async def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    session = async_sessionmaker(engine, expire_on_commit=False)()

    now = datetime.utcnow()
    rows = []
    for i in range(n):
        ts = now - timedelta(days=i % 400, hours=i % 24)
        k = i % 6
        rows.append(SellerLedgerEntry(
            tenant_id=TID, entry_type=TYPES[k], ref_id=f"r{i}",
            amount_cents=AMTS[k], currency="USD", created_at=ts))
    session.add_all(rows)
    await session.commit()
    print(f"seeded {n} ledger entries for tenant={TID}")

    for period in ("month", "day"):
        t0 = time.perf_counter()
        rep = await income_report(session, TID, period, preset="quarter")
        dt = (time.perf_counter() - t0) * 1000
        print(f"period={period:<5} buckets={rep['total_buckets']:<4} "
              f"rows={len(rep['rows'])} net_cents={rep['totals']['net_cents']} "
              f"time={dt:.1f}ms")

    await session.close()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
