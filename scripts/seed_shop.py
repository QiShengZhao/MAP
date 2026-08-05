"""商城种子数据：平台租户 + 运费分区 + 示例商品（幂等，可重复执行）。

切换数据库或初始化新环境后运行，让商城立刻可浏览、可下单：
    python scripts/seed_shop.py

已存在的分区/商品按 name 识别并更新费率，不会重复创建。
Stripe 渠道商品无需 waffo_product_id；下单走 Stripe Checkout。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select                                    # noqa: E402

from app.domain.models import (PLATFORM_TENANT_SLUG, Product,    # noqa: E402
                               ShippingZone, Tenant)
from app.infra.db import session_factory                         # noqa: E402

# 覆盖北美 / 欧洲 / 亚太三大市场；费率单位为分
ZONES = [
    {"name": "North America",
     "countries": ["US", "CA", "MX"],
     "base_fee_cents": 599, "addl_item_fee_cents": 199,
     "per_kg_fee_cents": 350, "free_weight_g": 500},
    {"name": "Europe",
     "countries": ["GB", "DE", "FR", "IT", "ES", "NL", "BE", "CH", "AT",
                   "SE", "NO", "DK", "FI", "IE", "PT", "PL"],
     "base_fee_cents": 799, "addl_item_fee_cents": 249,
     "per_kg_fee_cents": 450, "free_weight_g": 500},
    {"name": "Asia Pacific",
     "countries": ["JP", "KR", "SG", "MY", "TH", "VN", "PH", "ID", "IN",
                   "AU", "NZ", "HK", "TW", "AE", "SA"],
     "base_fee_cents": 699, "addl_item_fee_cents": 199,
     "per_kg_fee_cents": 400, "free_weight_g": 500},
]

PRODUCTS = [
    {"name": "MAP Ceramic Mug",
     "description": "Matte-glazed 350 ml ceramic mug with the MAP monogram.",
     "price_cents": 1699, "stock": 120, "weight_g": 420,
     "zone": None},
    {"name": "MAP Canvas Tote",
     "description": "Heavyweight 12 oz cotton tote, reinforced handles.",
     "price_cents": 2299, "stock": 80, "weight_g": 300,
     "zone": None},
    {"name": "MAP Sticker Pack",
     "description": "Twelve die-cut vinyl stickers, weatherproof.",
     "price_cents": 899, "stock": 300, "weight_g": 60,
     "zone": None},
]


async def seed() -> None:
    async with session_factory() as db:
        tenant = await db.scalar(select(Tenant).where(
            Tenant.slug == PLATFORM_TENANT_SLUG))
        if not tenant:
            tenant = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                            plan="enterprise")
            db.add(tenant)
            await db.flush()
            print(f"created platform tenant: {tenant.id}")
        else:
            print(f"platform tenant exists: {tenant.id}")

        zone_by_name = {}
        for spec in ZONES:
            z = await db.scalar(select(ShippingZone).where(
                ShippingZone.tenant_id == tenant.id,
                ShippingZone.name == spec["name"]))
            if z:
                for k, v in spec.items():
                    setattr(z, k, v)
                print(f"updated zone: {spec['name']}")
            else:
                z = ShippingZone(tenant_id=tenant.id, **spec)
                db.add(z)
                await db.flush()
                print(f"created zone: {spec['name']} -> {z.id}")
            zone_by_name[spec["name"]] = z

        for spec in PRODUCTS:
            zone_name = spec.pop("zone", None)
            p = await db.scalar(select(Product).where(
                Product.tenant_id == tenant.id, Product.name == spec["name"]))
            fields = dict(spec, payment_provider="stripe", active=True,
                          currency="USD",
                          zone_id=(zone_by_name[zone_name].id
                                   if zone_name else None))
            if p:
                for k, v in fields.items():
                    setattr(p, k, v)
                print(f"updated product: {spec['name']}")
            else:
                db.add(Product(tenant_id=tenant.id, **fields))
                print(f"created product: {spec['name']}")

        await db.commit()
        print("\nshop seed complete")


if __name__ == "__main__":
    asyncio.run(seed())
