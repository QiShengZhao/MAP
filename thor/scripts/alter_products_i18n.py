"""products 表加多语言列（一次性）。"""
import asyncio
import sys

sys.path.insert(0, "/srv")

from sqlalchemy import text  # noqa: E402
from thor_platform.db import SessionLocal  # noqa: E402


async def main() -> None:
    async with SessionLocal() as db:
        await db.execute(text(
            "ALTER TABLE products ADD COLUMN IF NOT EXISTS names json "
            "NOT NULL DEFAULT '{}'::json"))
        await db.execute(text(
            "ALTER TABLE products ADD COLUMN IF NOT EXISTS descriptions json "
            "NOT NULL DEFAULT '{}'::json"))
        await db.commit()
        cols = (await db.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='products' ORDER BY ordinal_position"))).all()
        print("cols:", [c[0] for c in cols])


asyncio.run(main())
