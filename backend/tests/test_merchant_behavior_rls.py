"""PostgreSQL-only proof for merchant browser-event RLS boundaries.

This exercises the real AnalyticsEvent ORM table and a real forced RLS policy
under a NOSUPERUSER/NOBYPASSRLS role. It proves the database layer only; the
separate service-mesh/browser harness remains the cross-service authority test.
"""
import os
import uuid
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.schema import CreateTable

from thor_platform.config import settings
from thor.platform.infra import service_client
from MAPstore.backend.domain.commerce_order_models import (
    AnalyticsEvent, Order, PaymentRefundReceipt, ShopSession,
)
from MAPstore.services.shop_order import erp_internal_api


@pytest.mark.asyncio
async def test_merchant_browser_events_use_platform_rls_only_with_seller_filter(monkeypatch):
    url = os.environ.get("MERCHANT_BEHAVIOR_RLS_TEST_URL")
    if not url:
        pytest.skip("requires isolated PostgreSQL database")
    async_url = url.replace("postgresql+psycopg://", "postgresql+asyncpg://")
    engine = create_async_engine(async_url)
    suffix = uuid.uuid4().hex
    schema, role = f"merchant_{suffix}", f"merchant_reader_{suffix}"
    platform_tenant = "platform-tenant"
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            try:
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.execute(text(f"SET LOCAL search_path TO {schema}, public"))
                await conn.execute(text(f"CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS"))
                await conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
                for model in (AnalyticsEvent, Order, PaymentRefundReceipt, ShopSession):
                    await conn.execute(CreateTable(
                        model.__table__, include_foreign_key_constraints=[]))
                    await conn.execute(text(
                        f"GRANT SELECT ON {model.__tablename__} TO {role}"))
                await conn.execute(text("ALTER TABLE analytics_events ENABLE ROW LEVEL SECURITY"))
                await conn.execute(text("ALTER TABLE analytics_events FORCE ROW LEVEL SECURITY"))
                await conn.execute(text(
                    "CREATE POLICY tenant_isolation ON analytics_events "
                    "USING (tenant_id = current_setting('app.tenant_id', true)) "
                    "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"))

                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    now = datetime.utcnow()
                    db.add_all([
                        AnalyticsEvent(
                            tenant_id=platform_tenant, seller_tenant_id="seller-a",
                            source="shopfront", event="product_view", env=getattr(settings, "ENV", "prod"),
                            consent="granted", source_version="shopfront:merchant-consent-v2",
                            occurred_at=now, idempotency_key="rls-a",
                            # A forged client claim cannot change the column used by aggregation.
                            meta={"seller": "seller-b", "seller_tenant_id": "seller-b"}),
                        AnalyticsEvent(
                            tenant_id=platform_tenant, seller_tenant_id="seller-b",
                            source="shopfront", event="add_to_cart", env=getattr(settings, "ENV", "prod"),
                            consent="granted", source_version="shopfront:merchant-consent-v2",
                            occurred_at=now, idempotency_key="rls-b"),
                        AnalyticsEvent(
                            tenant_id=platform_tenant, seller_tenant_id="seller-a",
                            source="shopfront", event="begin_checkout", env=getattr(settings, "ENV", "prod"),
                            consent="granted", source_version="shopfront:merchant-consent-v2",
                            occurred_at=now, idempotency_key="rls-begin-a"),
                        AnalyticsEvent(
                            tenant_id=platform_tenant, seller_tenant_id="seller-b",
                            source="shopfront", event="payment_redirect", env=getattr(settings, "ENV", "prod"),
                            consent="granted", source_version="shopfront:merchant-consent-v2",
                            occurred_at=now, idempotency_key="rls-redirect-b"),
                        AnalyticsEvent(
                            tenant_id="foreign-platform", seller_tenant_id="seller-a",
                            source="shopfront", event="product_view", env=getattr(settings, "ENV", "prod"),
                            consent="granted", source_version="shopfront:merchant-consent-v2",
                            occurred_at=now, idempotency_key="rls-foreign"),
                    ])
                    await db.flush()
                    await db.execute(text(f"SET LOCAL ROLE {role}"))

                    # No context means forced RLS exposes no platform events.
                    assert await db.scalar(text("SELECT count(*) FROM analytics_events")) == 0

                    async def platform_id(_db):
                        return platform_tenant

                    monkeypatch.setattr(service_client.platform_client,
                                        "platform_tenant_id", platform_id)
                    seller_a = await erp_internal_api.merchant_funnel(
                        "seller-a", days=7, db=db)
                    seller_b = await erp_internal_api.merchant_funnel(
                        "seller-b", days=7, db=db)
                    stages_a = {stage["key"]: stage for stage in seller_a["stages"]}
                    stages_b = {stage["key"]: stage for stage in seller_b["stages"]}
                    assert stages_a["product_view"]["count"] == 1
                    assert stages_a["add_to_cart"]["count"] == 0
                    assert stages_a["begin_checkout"]["count"] == 1
                    assert stages_a["payment_redirect"]["count"] == 0
                    assert stages_b["product_view"]["count"] == 0
                    assert stages_b["add_to_cart"]["count"] == 1
                    assert stages_b["begin_checkout"]["count"] == 0
                    assert stages_b["payment_redirect"]["count"] == 1

                    # merchant_funnel restores the no-context entry scope.
                    assert await db.scalar(text("SELECT count(*) FROM analytics_events")) == 0
                    await db.execute(text("RESET ROLE"))
            finally:
                if tx.is_active:
                    await tx.rollback()
    finally:
        await engine.dispose()
