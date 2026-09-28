"""T15 isolated PostgreSQL proof for server-side transaction facts."""
from __future__ import annotations

from datetime import datetime, timedelta
import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.engine import make_url

from MAPstore.backend.domain.commerce_order_models import (
    Order, PaymentRefundReceipt, ProcessedWebhookEvent,
)
from MAPstore.services.shop_order.erp_internal_api import merchant_transaction_facts


@pytest.mark.asyncio
async def test_t15_provider_facts_are_scoped_deduplicated_and_boundary_safe():
    raw_url = os.getenv("T15_TRANSACTION_FACTS_PG_URL") or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set T15_TRANSACTION_FACTS_PG_URL to isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T15 facts tests require local PostgreSQL postgres")
    schema = "t15_facts_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            await conn.run_sync(Order.__table__.create)
            await conn.run_sync(PaymentRefundReceipt.__table__.create)
            await conn.run_sync(ProcessedWebhookEvent.__table__.create)
        start = datetime(2026, 9, 1, 0, 0, 0)
        end = start + timedelta(days=2)
        async with sessions() as db:
            paid = Order(tenant_id="buyer-a", seller_tenant_id="merchant-a", user_id="u-a",
                         order_no="T15-A-1", status="paid", currency="USD",
                         total_cents=1000, address={"country": "US"},
                         payment_ref="pi_t15_a", paid_at=start)
            boundary = Order(tenant_id="buyer-a", seller_tenant_id="merchant-a", user_id="u-a",
                             order_no="T15-A-2", status="paid", currency="USD",
                             total_cents=999, address={"country": "US"},
                             payment_ref="pi_t15_boundary", paid_at=end)
            other = Order(tenant_id="buyer-b", seller_tenant_id="merchant-b", user_id="u-b",
                          order_no="T15-B-1", status="paid", currency="USD",
                          total_cents=9000, address={"country": "US"},
                          payment_ref="pi_t15_b", paid_at=start)
            no_provider_fact = Order(tenant_id="buyer-a", seller_tenant_id="merchant-a", user_id="u-a",
                                     order_no="T15-A-3", status="paid", currency="USD",
                                     total_cents=700, address={"country": "US"}, paid_at=start)
            for row in (paid, boundary, other, no_provider_fact):
                db.add(row)
            await db.flush()
            boundary_id = boundary.id
            receipt = PaymentRefundReceipt(
                tenant_id="buyer-a", provider="stripe", provider_refund_id="re_t15_a",
                order_id=paid.id, order_no=paid.order_no, payment_ref=paid.payment_ref,
                amount_cents=200, cumulative_refunded_cents=200, currency="USD",
                idempotency_key="t15-refund-a", status="succeeded",
                provider_verified_at=start + timedelta(hours=1))
            db.add(receipt)
            db.add(ProcessedWebhookEvent(
                provider="stripe", event_id="evt-t15-failed",
                event_type="refund.failed", order_id=paid.id,
                order_no=paid.order_no, payment_ref=paid.payment_ref,
                refund_ref="re-t15-failed", processing_outcome="retryable_failure",
                verified_at=None))
            await db.commit()
            duplicate = PaymentRefundReceipt(
                tenant_id="buyer-a", provider="stripe", provider_refund_id="re_t15_a",
                order_id=paid.id, order_no=paid.order_no, payment_ref=paid.payment_ref,
                amount_cents=200, cumulative_refunded_cents=400, currency="USD",
                idempotency_key="t15-refund-a", status="succeeded",
                provider_verified_at=start + timedelta(hours=1))
            db.add(duplicate)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()
            facts = await merchant_transaction_facts(db, "merchant-a", start, end, "US")
            assert facts["paid_count"] == 1
            assert facts["gmv_by_currency"] == [{"currency": "USD", "count": 1, "amount_cents": 1000}]
            assert facts["refunds_by_currency"] == [{"currency": "USD", "count": 1, "amount_cents": 200}]
            assert facts["net_by_currency"] == [{"currency": "USD", "count": 0, "amount_cents": 800}]
            empty = await merchant_transaction_facts(db, "merchant-a", start, end, "DE")
            assert empty["paid_count"] == 0 and empty["gmv_by_currency"] == []
            scoped = await merchant_transaction_facts(db, "merchant-b", start, end, "US")
            assert scoped["gmv_by_currency"][0]["amount_cents"] == 9000
            assert all("analytics" not in str(value) for value in facts.values())
            assert (await db.scalar(select(Order.id).where(Order.id == boundary_id))) == boundary_id
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin.dispose()
