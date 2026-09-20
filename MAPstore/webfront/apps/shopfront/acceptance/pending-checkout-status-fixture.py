import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, "/Users/feifei/MAP/backend")
sys.path.insert(0, "/Users/feifei/MAP")
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import Order


async def main():
    if len(sys.argv) != 3 or sys.argv[2] != "paid":
        raise SystemExit("usage: pending-checkout-status-fixture.py ORDER_NO paid")
    root = Path(os.environ["MAP_STOREFRONT_ACCEPTANCE_DIR"])
    engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'order.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        order = await session.scalar(select(Order).where(Order.order_no == sys.argv[1]))
        if not order:
            raise RuntimeError(f"fixture order not found: {sys.argv[1]}")
        order.status = "paid"
        order.paid_at = datetime.now(timezone.utc)
        await session.commit()
    await engine.dispose()


asyncio.run(main())
