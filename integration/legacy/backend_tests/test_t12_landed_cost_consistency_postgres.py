"""T12 PostgreSQL facts for tenant/market landed-cost quote boundaries.

The test uses one disposable random schema and only the existing Order-owned
tax rules. It proves that a configured market is server-confirmed while an
unconfigured market remains explicitly unquoted, and that quote identities
cannot be reused across merchants or basket changes.
"""
import os
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.commerce_order_models import TaxRule
from MAPstore.backend.platform_services.shop_tax import compute_tax
from MAPstore.services.shop_common import _resolve_tax_rule
from MAPstore.services.shop_order.api import _landed_cost_quote_id, _quote_tax_public


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def landed_cost_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T12 PG tests require local PostgreSQL postgres")
    schema = "t12_landed_cost_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            await conn.run_sync(TaxRule.__table__.create)
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def session():
            async with factory() as db:
                try:
                    yield db
                finally:
                    await db.rollback()

        yield session
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin.dispose()


async def test_postgres_two_merchants_two_markets_keep_quote_facts_isolated(landed_cost_pg):
    async with landed_cost_pg() as db:
        db.add_all([
            TaxRule(tenant_id="merchant-a", country="DE", name="DE DDP",
                    rate_bps=1900, duty_rate_bps=500, incoterm="DDP", active=True),
            TaxRule(tenant_id="merchant-b", country="CA", name="CA DDU",
                    rate_bps=1300, duty_rate_bps=300, incoterm="DDU", active=True),
        ])
        await db.commit()

    async with landed_cost_pg() as db:
        rule_a = await _resolve_tax_rule(db, "merchant-a", "DE")
        rule_b = await _resolve_tax_rule(db, "merchant-b", "CA")
        unknown = await _resolve_tax_rule(db, "merchant-a", "US")
        tax_a = compute_tax(rule_a, 10_000, 1_000)
        tax_b = compute_tax(rule_b, 10_000, 1_000)
        view_a = _quote_tax_public(tax_a, rule_a)
        view_b = _quote_tax_public(tax_b, rule_b)
        view_unknown = _quote_tax_public(compute_tax(unknown, 10_000, 1_000), unknown)

    assert view_a["status"] == "confirmed" and view_a["source"] == "server"
    assert view_a["collected"] is True and view_a["tax_cents"] > 0
    assert view_b["status"] == "confirmed" and view_b["source"] == "server"
    assert view_b["collected"] is False and view_b["due_on_delivery_cents"] > 0
    assert view_unknown["status"] == "not_quoted"
    assert view_unknown["tax_cents"] is None and view_unknown["duty_cents"] is None

    quote_a = _landed_cost_quote_id(
        country="DE", currency="USD", shop_id="merchant-a",
        lines=[("product-a", "sku-a", 1)], subtotal_cents=10_000,
        shipping_fee_cents=1_000, tax=view_a)
    quote_b = _landed_cost_quote_id(
        country="CA", currency="USD", shop_id="merchant-b",
        lines=[("product-b", "sku-b", 1)], subtotal_cents=10_000,
        shipping_fee_cents=1_000, tax=view_b)
    quote_a_qty_changed = _landed_cost_quote_id(
        country="DE", currency="USD", shop_id="merchant-a",
        lines=[("product-a", "sku-a", 2)], subtotal_cents=20_000,
        shipping_fee_cents=1_000, tax=view_a)
    assert len({quote_a, quote_b, quote_a_qty_changed}) == 3
