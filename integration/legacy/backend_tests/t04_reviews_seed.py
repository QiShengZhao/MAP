"""Add a pending-only product for the isolated T04 review acceptance."""

import asyncio
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.domain.models import Tenant, TenantMember, User
from MAPstore.backend.domain.catalog_models import Product, ProductReview


async def main():
    root = Path(os.environ["T04_REVIEWS_SQLITE_ROOT"])
    merchant_email = os.getenv("T04_MERCHANT_EMAIL", "mapping-a@example.com")
    platform_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'platform.db'}")
    catalog_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'catalog.db'}")
    platform = async_sessionmaker(platform_engine, expire_on_commit=False)
    catalog = async_sessionmaker(catalog_engine, expire_on_commit=False)
    async with platform() as session:
        user = await session.scalar(select(User).where(User.email == merchant_email))
        member = await session.scalar(select(TenantMember).where(TenantMember.user_id == user.id)) if user else None
        merchant = await session.scalar(select(Tenant).where(Tenant.id == member.tenant_id)) if member else None
    if merchant is None:
        raise RuntimeError("T04 merchant was not created by the isolated harness")
    async with catalog() as session:
        session.add(Product(
            id="t04-review-pending-only", tenant_id=merchant.id,
            name="T04 Pending Review Product", slug="t04-review-pending-only",
            description="A real product whose only review is awaiting moderation.",
            price_cents=4200, currency="USD", stock=5,
            category_id="mapping-a-electronics", payment_provider="stripe",
        ))
        session.add(ProductReview(
            id="t04-pending-review", tenant_id=merchant.id,
            product_id="t04-review-pending-only", user_id="t04-buyer",
            order_id="t04-order", order_item_id="t04-order-item", rating=5,
            title="Not public yet", body="Awaiting moderation", status="pending",
            display_name="T04 Buyer",
        ))
        await session.commit()
    await platform_engine.dispose()
    await catalog_engine.dispose()
    print("T04 review fixture seeded PENDING_ONLY=t04-review-pending-only", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
