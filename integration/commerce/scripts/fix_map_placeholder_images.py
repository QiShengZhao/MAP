"""一次性补图脚本：为没有本地图的 MAP 周边商品生成简约品牌 SVG 占位图并上传 minio。

用法（服务器 api 容器内）：
    docker cp scripts/fix_map_placeholder_images.py map-api-1:/tmp/
    docker exec map-api-1 python /tmp/fix_map_placeholder_images.py
"""
import asyncio
import logging
import sys
import xml.sax.saxutils as sx
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sqlalchemy import select  # noqa: E402

from MAPstore.backend.domain.catalog_models import Product
from thor.core.db import session_factory  # noqa: E402
from thor.core.object_storage import object_storage  # noqa: E402

log = logging.getLogger("fix-map-images")


def make_placeholder_svg(name: str) -> bytes:
    """800x800 简约品牌占位图（白底 + 品牌蓝条 + 商品名），返回 SVG bytes。"""
    words = sx.escape(name).split()
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if len(trial) <= 16 or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    lines = (lines or [name])[:3]
    line_h = 60
    y = 400 - (len(lines) * line_h) // 2 + 20
    texts = "".join(
        f'<text x="400" y="{y + i * line_h}" text-anchor="middle" '
        f'font-family="system-ui,-apple-system,sans-serif" '
        f'font-size="42" font-weight="600" fill="#5a6070">{ln}</text>'
        for i, ln in enumerate(lines))
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="800" height="800" viewBox="0 0 800 800">
<rect width="800" height="800" fill="#f5f6fa"/>
<rect width="800" height="14" fill="#1f54e8"/>
{texts}
<text x="400" y="712" text-anchor="middle" font-family="system-ui,-apple-system,sans-serif" font-size="26" letter-spacing="6" fill="#a0a6b4">MAP SHOP</text>
</svg>"""
    return svg.encode("utf-8")


async def main() -> None:
    fixed = 0
    async with session_factory() as db:
        rows = (await db.scalars(
            select(Product).where(Product.image_url.like("https://picsum%"))
        )).all()
        log.info("%d products still on picsum", len(rows))
        for p in rows:
            key = object_storage.product_image_key(f"{p.id}.svg")
            await object_storage.put(key, make_placeholder_svg(p.name),
                                     mime="image/svg+xml")
            p.image_url = key
            fixed += 1
            log.info("placeholder uploaded %s (%s, active=%s)",
                     key, p.name, p.active)
        await db.commit()
    log.info("done: %d MAP products got placeholder images", fixed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
