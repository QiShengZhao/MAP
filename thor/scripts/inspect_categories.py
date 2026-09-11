"""查看 shop_categories 结构（含是否已有 names 列）。"""
import asyncio
import sys

sys.path.insert(0, "/srv")

from sqlalchemy import text  # noqa: E402
from thor_platform.db import SessionLocal  # noqa: E402


async def main() -> None:
    async with SessionLocal() as db:
        cols = (await db.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='shop_categories' ORDER BY ordinal_position"))).all()
        print("COLUMNS:", [(c[0], c[1]) for c in cols])
        rows = (await db.execute(text(
            "SELECT id, slug, name, sort_order FROM shop_categories "
            "ORDER BY sort_order NULLS LAST"))).all()
        print("COUNT:", len(rows))
        for r in rows:
            print(r[0][:8], "|", r[1], "|", r[2], "|", r[3])


asyncio.run(main())
