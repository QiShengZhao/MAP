"""完整导出所有商品（含 NULL 字段，用 session_factory 保证 RLS 可见性）。"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy import select  # noqa: E402
from MAPstore.backend.domain.catalog_models import Product
from thor.core.db import session_factory  # noqa: E402


async def main() -> None:
    async with session_factory() as db:
        rows = (await db.scalars(
            select(Product).order_by(Product.created_at))).all()
        print("TOTAL:", len(rows))
        for p in rows:
            print(json.dumps({"id": p.id, "active": p.active,
                              "name": p.name,
                              "desc": (p.description or "")[:60]},
                             ensure_ascii=False))


asyncio.run(main())
