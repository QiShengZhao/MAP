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

from app.domain.models import PLATFORM_TENANT_SLUG, Tenant
from MAPstore.backend.domain.catalog_models import Product, ShopCategory
from MAPstore.backend.domain.commerce_order_models import ShippingZone, TaxRule
from app.infra.db import session_factory                         # noqa: E402

# 覆盖北美 / 欧洲 / 亚太三大市场；费率单位为分
ZONES = [
    {"name": "North America",
     "countries": ["US", "CA", "MX"],
     "base_fee_cents": 599, "addl_item_fee_cents": 199,
     "per_kg_fee_cents": 350, "free_weight_g": 500,
     "currency": "USD", "warehouse": "US-LAX"},
    {"name": "Europe",
     "countries": ["GB", "DE", "FR", "IT", "ES", "NL", "BE", "CH", "AT",
                   "SE", "NO", "DK", "FI", "IE", "PT", "PL"],
     "base_fee_cents": 799, "addl_item_fee_cents": 249,
     "per_kg_fee_cents": 450, "free_weight_g": 500,
     "currency": "EUR", "warehouse": "DE-FRA"},
    {"name": "Asia Pacific",
     "countries": ["JP", "KR", "SG", "MY", "TH", "VN", "PH", "ID", "IN",
                   "AU", "NZ", "HK", "TW", "AE", "SA"],
     "base_fee_cents": 699, "addl_item_fee_cents": 199,
     "per_kg_fee_cents": 400, "free_weight_g": 500,
     "currency": "JPY", "warehouse": "JP-TYO"},
]

# 税规：税率与起征点会随各国政策变动，上线前务必核对当期口径。
# 这里给的是一份保守的起步配置，欧盟按 IOSS（≤150 欧元代收增值税）设计。
TAX_RULES = [
    # 兜底：未单独配置的国家不代收，改由承运商向买家收取
    {"country": "", "name": "Default (duties on delivery)", "kind": "vat",
     "rate_bps": 0, "duty_rate_bps": 0, "incoterm": "DDU",
     "price_includes_tax": False},
    # 美国：Section 321 低值豁免，800 美元以下免税免关税
    {"country": "US", "name": "US import (Section 321)", "kind": "sales_tax",
     "rate_bps": 0, "duty_rate_bps": 0, "de_minimis_cents": 80_000,
     "de_minimis_waives_tax": True, "incoterm": "DDP",
     "price_includes_tax": False},
    # 欧盟主要市场：B2C 法定含税标价，IOSS 下代收增值税
    {"country": "DE", "name": "Germany VAT", "kind": "vat", "rate_bps": 1900,
     "incoterm": "DDP", "price_includes_tax": True, "shipping_taxable": True},
    {"country": "FR", "name": "France TVA", "kind": "vat", "rate_bps": 2000,
     "incoterm": "DDP", "price_includes_tax": True, "shipping_taxable": True},
    {"country": "NL", "name": "Netherlands BTW", "kind": "vat",
     "rate_bps": 2100, "incoterm": "DDP", "price_includes_tax": True,
     "shipping_taxable": True},
    {"country": "GB", "name": "UK VAT", "kind": "vat", "rate_bps": 2000,
     "incoterm": "DDP", "price_includes_tax": True, "shipping_taxable": True},
    # 澳大利亚 GST：低值进口商品由卖家代收
    {"country": "AU", "name": "Australia GST", "kind": "gst", "rate_bps": 1000,
     "incoterm": "DDP", "price_includes_tax": True, "shipping_taxable": True},
]

CATEGORIES = [
    {"slug": "drinkware", "name": "Drinkware", "sort_order": 10,
     "description": "Mugs and bottles."},
    {"slug": "bags", "name": "Bags", "sort_order": 20,
     "description": "Totes and carriers."},
    {"slug": "accessories", "name": "Accessories", "sort_order": 30,
     "description": "Stickers and small goods."},
]

PRODUCTS = [
    {"name": "MAP Ceramic Mug",
     "description": "Matte-glazed 350 ml ceramic mug with the MAP monogram.",
     "price_cents": 1699, "stock": 120, "weight_g": 420,
     "zone": None, "category": "drinkware"},
    {"name": "MAP Canvas Tote",
     "description": "Heavyweight 12 oz cotton tote, reinforced handles.",
     "price_cents": 2299, "stock": 80, "weight_g": 300,
     "zone": None, "category": "bags"},
    {"name": "MAP Sticker Pack",
     "description": "Twelve die-cut vinyl stickers, weatherproof.",
     "price_cents": 899, "stock": 300, "weight_g": 60,
     "zone": None, "category": "accessories"},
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

        for spec in TAX_RULES:
            r = await db.scalar(select(TaxRule).where(
                TaxRule.tenant_id == tenant.id,
                TaxRule.country == spec["country"]))
            if r:
                for k, v in spec.items():
                    setattr(r, k, v)
                print(f"updated tax rule: {spec['country'] or '<default>'}")
            else:
                db.add(TaxRule(tenant_id=tenant.id, **spec))
                print(f"created tax rule: {spec['country'] or '<default>'}")

        cat_by_slug = {}
        for spec in CATEGORIES:
            c = await db.scalar(select(ShopCategory).where(
                ShopCategory.tenant_id == tenant.id,
                ShopCategory.slug == spec["slug"]))
            if c:
                for k, v in spec.items():
                    setattr(c, k, v)
                print(f"updated category: {spec['slug']}")
            else:
                c = ShopCategory(tenant_id=tenant.id, **spec)
                db.add(c)
                await db.flush()
                print(f"created category: {spec['slug']}")
            cat_by_slug[spec["slug"]] = c

        for spec in PRODUCTS:
            spec = dict(spec)
            zone_name = spec.pop("zone", None)
            cat_slug = spec.pop("category", None)
            p = await db.scalar(select(Product).where(
                Product.tenant_id == tenant.id, Product.name == spec["name"]))
            fields = dict(spec, payment_provider="stripe", active=True,
                          currency="USD",
                          category_id=(cat_by_slug[cat_slug].id
                                       if cat_slug else ""),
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
