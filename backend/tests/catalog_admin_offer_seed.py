"""Seed only the temporary Catalog database used by the T11 browser run."""
import asyncio
import os
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from thor.domain.models import Tenant, TenantMember, User
from MAPstore.backend.domain.catalog_models import (
    MarketplaceOffer, MarketplaceOfferAudit, MarketplaceProduct, Product, ProductVariant,
)


async def main():
    root = Path(os.environ["T11_SQLITE_ROOT"])
    admin_email = os.getenv("T11_PLATFORM_ADMIN_EMAIL", "mapping-admin@example.com")
    merchant_email = os.getenv("T11_MERCHANT_EMAIL", "mapping-a@example.com")
    platform_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'platform.db'}")
    catalog_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'catalog.db'}")
    platform = async_sessionmaker(platform_engine, expire_on_commit=False)
    catalog = async_sessionmaker(catalog_engine, expire_on_commit=False)
    async with platform() as session:
        platform_tenant = await session.scalar(select(Tenant).where(Tenant.slug == "platform"))
        merchant_user = await session.scalar(select(User).where(User.email == merchant_email))
        merchant_member = await session.scalar(select(TenantMember).where(TenantMember.user_id == merchant_user.id)) if merchant_user else None
        merchant = await session.scalar(select(Tenant).where(Tenant.id == merchant_member.tenant_id)) if merchant_member else None
        admin = await session.scalar(select(User).where(User.email == admin_email))
    if not platform_tenant or not merchant or not admin:
        raise RuntimeError("T11 fixture users/tenants were not created by the isolation harness")
    snapshot = {
        "name": "T11 Exact Keyboard", "description": "A real isolated offer fixture.",
        "image_url": "/isolated/t11-keyboard.png", "category_id": "mapping-a-electronics",
        "product_kind": "simple", "variant": {"id": "offer-variant-1", "sku": "T11-EXACT-1"},
    }
    async with catalog() as session:
        session.add(Product(id="offer-product-1", tenant_id=merchant.id,
                            name="T11 Exact Keyboard", slug="t11-exact-keyboard",
                            description=snapshot["description"], image_url=snapshot["image_url"],
                            price_cents=1200, currency="USD", stock=10,
                            category_id=snapshot["category_id"], product_kind="simple"))
        session.add(ProductVariant(id="offer-variant-1", tenant_id=merchant.id,
                                   product_id="offer-product-1", sku="T11-EXACT-1",
                                   options={"Layout": "US"}, price_cents=1200, stock=10))
        session.add(MarketplaceProduct(id="offer-master-1", tenant_id=platform_tenant.id,
                                       title="T11 Exact Keyboard", brand="T11",
                                       model="EXACT-1", specification="US layout, exact SKU",
                                       created_by=admin.id))
        session.add(MarketplaceOffer(
            id="offer-1", tenant_id=platform_tenant.id,
            catalog_product_id="offer-master-1", seller_tenant_id=merchant.id,
            product_id="offer-product-1", variant_id="offer-variant-1",
            condition="new", identity_hash="0" * 64, source_snapshot=snapshot,
            reviewed_by=admin.id))
        base = datetime.utcnow() - timedelta(minutes=30)
        for index in range(26):
            session.add(MarketplaceOfferAudit(
                id=f"offer-audit-{index:02d}", tenant_id=platform_tenant.id,
                offer_id="offer-1", action="approved" if index == 0 else "reapproved",
                reason=f"isolated T11 audit event {index}", catalog_product_id="offer-master-1",
                seller_tenant_id=merchant.id, product_id="offer-product-1",
                variant_id="offer-variant-1", condition="new", identity_hash="0" * 64,
                source_snapshot=snapshot, reviewed_by=admin.id,
                created_at=base + timedelta(minutes=index)))
        await session.commit()
    await platform_engine.dispose()
    await catalog_engine.dispose()
    print("T11 fixture seeded PRODUCT=offer-product-1 VARIANT=offer-variant-1 MASTER=offer-master-1 OFFER=offer-1", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
