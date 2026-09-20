"""商品图片迁移到 minio（方案 A 数据落地，一次性脚本）。

把 scripts/product_images/ 本地棚拍图上传到 minio（products/<product_id>.jpg），
并把 Neon public.products.image_url 从 picsum 占位 URL 改为 minio 对象键。

在服务器上执行（api 容器内已内置应用代码与 S3/DATABASE env）：
    docker cp scripts/product_images map-api-1:/tmp/product_images
    docker cp scripts/migrate_product_images_minio.py map-api-1:/tmp/
    docker exec map-api-1 python /tmp/migrate_product_images_minio.py
"""
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, "/srv")  # 容器 WORKDIR，保证能 import app.* 与 scripts.*

from sqlalchemy import select  # noqa: E402

from MAPstore.backend.domain.catalog_models import Product
from thor_platform.db import session_factory  # noqa: E402
from thor_platform.object_storage import object_storage  # noqa: E402
from scripts.shop_assets import IMAGES  # noqa: E402

log = logging.getLogger("migrate.product-images")
IMG_DIR = Path("/tmp/product_images")


async def main() -> None:
    uploaded = 0
    async with session_factory() as db:
        rows = (await db.scalars(
            select(Product).where(Product.image_url.like("https://picsum%"))
        )).all()
        log.info("found %d products with picsum placeholder images", len(rows))
        for p in rows:
            fname = IMAGES.get(p.name)
            if not fname:
                log.warning("no local image mapping for product %s (%s)",
                            p.id, p.name)
                continue
            path = IMG_DIR / fname
            if not path.exists():
                log.warning("missing image file %s for product %s", path, p.id)
                continue
            key = object_storage.product_image_key(f"{p.id}.jpg")
            await object_storage.put(key, path.read_bytes(),
                                     mime="image/jpeg")
            p.image_url = key
            uploaded += 1
            log.info("uploaded %s <- %s (%s)", key, fname, p.name)
        await db.commit()
    log.info("done: %d products migrated to minio", uploaded)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
