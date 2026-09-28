import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from thor.domain.models import SellerShop, Tenant


async def main():
    root = Path(os.environ["MAP_STOREFRONT_ACCEPTANCE_DIR"])
    platform_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'platform.db'}")
    order_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'order.db'}")
    platform = async_sessionmaker(platform_engine, expire_on_commit=False)
    order_db = async_sessionmaker(order_engine, expire_on_commit=False)
    async with platform() as session:
        shop = await session.scalar(select(SellerShop).where(SellerShop.store_slug == "local-storefront"))
        platform_tenant = await session.scalar(select(Tenant).where(Tenant.slug == "platform"))
        if not shop or not platform_tenant:
            raise RuntimeError("T13 storefront fixture requires the existing shop and platform tenant")
    stamp = str(int(time.time() * 1000))[-12:]
    order_no = f"T13-{stamp}"
    token = f"t13-token-{stamp}"
    async with order_db() as session:
        order = Order(
            tenant_id=platform_tenant.id,
            seller_tenant_id=shop.tenant_id,
            user_id="",
            order_no=order_no,
            status="pending_payment",
            is_test=True,
            currency="USD",
            subtotal_cents=4200,
            shipping_fee_cents=1499,
            total_cents=5699,
            tax_cents=0,
            address={"name": "T13 Buyer", "country": "US", "state": "CA", "city": "Los Angeles", "line1": "123 T13 Test Street", "zip": "90001"},
            guest_email="t13-buyer@example.com",
            guest_token_hash=hashlib.sha256(token.encode()).hexdigest(),
            checkout_idempotency_key=f"t13-key-{stamp}",
            checkout_request_hash="t13-fixture",
            checkout_url="",
            payment_provider="stripe",
            payment_ref=f"t13-fixture-{stamp}",
            incoterm="DDU",
        )
        session.add(order)
        await session.flush()
        session.add(OrderItem(
            tenant_id=platform_tenant.id,
            order_id=order.id,
            product_id=os.environ.get("SHOPFRONT_T13_PRODUCT", "test-checkout-a-product-4"),
            product_name="T13 Real Pending Product",
            unit_price_cents=4200,
            qty=1,
        ))
        await session.commit()
    (root / "t13-lookup-scenario.json").write_text(json.dumps({
        "order_no": order_no,
        "token": token,
        "delay_call": 5,
        "delay_seconds": 0.1,
        "failure_status": 502,
    }), encoding="utf-8")
    await platform_engine.dispose()
    await order_engine.dispose()
    print(json.dumps({"order_no": order_no, "token": token, "product_id": os.environ.get("SHOPFRONT_T13_PRODUCT", "test-checkout-a-product-4"), "shop": "local-storefront", "currency": "USD"}))


asyncio.run(main())
