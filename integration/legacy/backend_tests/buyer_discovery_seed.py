"""Seed only the temporary Catalog database used by T09 browser acceptance."""
import asyncio
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from thor.domain.models import Tenant, TenantMember, User
from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import Product, ProductReview


async def main():
    root = Path(os.environ["T09_SQLITE_ROOT"])
    platform_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'platform.db'}")
    catalog_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'catalog.db'}")
    platform = async_sessionmaker(platform_engine, expire_on_commit=False)
    catalog = async_sessionmaker(catalog_engine, expire_on_commit=False)
    merchant_email = os.getenv("T09_MERCHANT_EMAIL", "mapping-a@example.com")
    async with platform() as session:
        platform_tenant = await session.scalar(select(Tenant).where(Tenant.slug == "platform"))
        user = await session.scalar(select(User).where(User.email == merchant_email))
        member = await session.scalar(select(TenantMember).where(TenantMember.user_id == user.id)) if user else None
        merchant = await session.scalar(select(Tenant).where(Tenant.id == member.tenant_id)) if member else None
    if merchant is None or platform_tenant is None:
        raise RuntimeError("T09 merchant was not created by the isolated harness")
    async with catalog() as session:
        definition = ShopAttributeDef(id="t09-brand-definition", tenant_id=merchant.id,
                                      category_id="mapping-a-electronics", key="brand", kind="text")
        platform_definition = ShopAttributeDef(id="t09-platform-brand-definition", tenant_id=platform_tenant.id,
                                               category_id="platform-electronics", key="brand", kind="text")
        session.add_all([definition, platform_definition])
        for index in range(26):
            brand = "Northstar" if index < 13 else "Atlas"
            product_id = f"t09-product-{index:02d}"
            session.add(Product(id=product_id, tenant_id=merchant.id, name=f"T09 {brand} Device {index:02d}",
                                slug=product_id, description=f"T09 searchable {brand} catalog item",
                                price_cents=2400 if brand == "Northstar" else 2600, currency="USD",
                                stock=10, category_id="mapping-a-electronics", payment_provider="stripe"))
            session.add(ProductAttribute(id=f"t09-attribute-{index:02d}", tenant_id=merchant.id,
                                         product_id=product_id, attribute_def_id=definition.id,
                                         value_json={"value": brand}))
            session.add(ProductReview(id=f"t09-review-{index:02d}", tenant_id=merchant.id,
                                      product_id=product_id, user_id="t09-buyer", order_id=f"t09-order-{index:02d}",
                                      order_item_id=f"t09-item-{index:02d}", rating=5 if brand == "Northstar" else 4,
                                      status="published", display_name="T09 Buyer"))
            platform_product_id = f"t09-platform-product-{index:02d}"
            session.add(Product(id=platform_product_id, tenant_id=platform_tenant.id,
                                name=f"T09 {brand} Platform Device {index:02d}", slug=platform_product_id,
                                description=f"T09 platform searchable {brand} catalog item",
                                price_cents=2400 if brand == "Northstar" else 2600, currency="USD",
                                stock=10, category_id="platform-electronics", payment_provider="stripe"))
            session.add(ProductAttribute(id=f"t09-platform-attribute-{index:02d}", tenant_id=platform_tenant.id,
                                         product_id=platform_product_id, attribute_def_id=platform_definition.id,
                                         value_json={"value": brand}))
        await session.commit()
    await platform_engine.dispose()
    await catalog_engine.dispose()
    print("T09 fixture seeded PRODUCTS=26 BRANDS=Northstar,Atlas CATEGORY=mapping-a-electronics", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
