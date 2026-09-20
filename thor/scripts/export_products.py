"""导出商品清单：id / name / description（供翻译表生成）。"""
import asyncio
import json
import sys

sys.path.insert(0, "/srv")

from sqlalchemy import text  # noqa: E402
from thor_platform.db import SessionLocal  # noqa: E402


async def main() -> None:
    async with SessionLocal() as db:
        rows = (await db.execute(text(
            "SELECT id, name, description, active FROM products "
            "WHERE tenant_id = (SELECT id FROM tenants WHERE slug='platform') "
            "ORDER BY created_at"))).all()
        out = [{"id": r[0], "name": r[1], "description": r[2] or "",
                "active": r[3]} for r in rows]
        print(json.dumps(out, ensure_ascii=False, indent=1))


asyncio.run(main())
