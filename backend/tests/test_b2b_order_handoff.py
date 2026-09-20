"""Focused schema and receipt contracts for approved B2B order handoff."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, select

from thor_platform.db_base import Base
from MAPstore.backend.domain.e2_customers import CustomerProfile
from MAPstore.backend.domain.e2_customers import SubscriptionBillingReceipt
from MAPstore.backend.domain.e3_b2b import B2bQuoteRequest
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain.order_models import B2bOrderHandoff, SubscriptionOrderHandoff
from MAPstore.backend.domain.erp_models import CrmContact
from MAPstore.services.shop_erp import membership_b2b as service
from MAPstore.services.shop_order import erp_internal_api as order_authority


async def _active_contact(db_session, *, tenant_id: str,
                          contact_id: str) -> None:
    db_session.add(CrmContact(
        id=contact_id, tenant_id=tenant_id, name="Handoff fixture",
        email=f"{tenant_id}-{contact_id}@example.test"))
    await db_session.flush()


def test_b2b_handoff_create_all_declares_one_status_index(tmp_path):
    """The model and migration must agree on one composite status index."""
    engine = create_engine(f"sqlite:///{tmp_path / 'schema.db'}")
    Base.metadata.create_all(engine)
    indexes = inspect(engine).get_indexes(B2bOrderHandoff.__tablename__)
    named = [row["name"] for row in indexes
             if row["name"] == "ix_b2b_order_handoffs_status"]
    assert named == ["ix_b2b_order_handoffs_status"]
    assert next(row for row in indexes
                if row["name"] == "ix_b2b_order_handoffs_status")["column_names"] == [
                    "status", "updated_at"]
    engine.dispose()


async def test_handoff_binds_contact_and_replays_without_second_order(db_session):
    await _active_contact(
        db_session, tenant_id="tenant-a", contact_id="contact-a")
    await service.upsert_price_tier(
        db_session, tenant_id="tenant-a", product_id="product-a", min_qty=2,
        unit_price_cents=900, currency="USD")
    db_session.add(CustomerProfile(
        id="profile-a", tenant_id="tenant-a", contact_id="contact-a",
        user_id="user-a", tier="gold"))
    await db_session.flush()
    quote = await service.create_quote(
        db_session, tenant_id="tenant-a", contact_id="contact-a",
        lines=[{"product_id": "product-a", "qty": 2}], currency="USD",
        moq=2)
    await service.submit_quote(db_session, tenant_id="tenant-a",
                               quote_id=quote.id)
    await service.approve_quote(db_session, tenant_id="tenant-a",
                                quote_id=quote.id, approved_by="approver")

    class Authority:
        calls = []

        async def create_order_from_approved_quote(self, payload):
            self.calls.append(payload)
            return {"order_id": "order-a", "status": "pending_payment",
                    "payment_provider": "invoice"}

    authority = Authority()
    result = await service.handoff_quote_to_order(
        db_session, tenant_id="tenant-a", quote_id=quote.id,
        idempotency_key="handoff-a", order_authority=authority)
    await db_session.commit()
    assert result["order_id"] == "order-a"
    assert authority.calls[0]["contact_snapshot"]["profile_id"] == "profile-a"

    replay = await service.handoff_quote_to_order(
        db_session, tenant_id="tenant-a", quote_id=quote.id,
        idempotency_key="handoff-a", order_authority=authority)
    assert replay["deduplicated"] is True
    assert len(authority.calls) == 1
    stored = await db_session.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote.id))
    assert stored.order_id == "order-a"

    try:
        await service.handoff_quote_to_order(
            db_session, tenant_id="tenant-a", quote_id=quote.id,
            idempotency_key="different-key", order_authority=authority)
    except service.QuoteStateError as exc:
        assert "another handoff key" in str(exc)
    else:
        raise AssertionError("a quote must not be rebound to another key")


async def test_order_authority_creates_invoice_order_and_replays(
        db_session, monkeypatch):
    reservations = []

    async def reserve(lines, *, tenant_id, release=False,
                      idempotency_key="", db=None):
        reservations.append((lines, tenant_id, release, idempotency_key))
        return {"ok": True}

    monkeypatch.setattr(order_authority.catalog_client, "adjust_stock", reserve)
    req = order_authority.B2bApprovedQuoteIn(
        tenant_id="tenant-a", quote_id="quote-a", contact_id="contact-a",
        quote_status="approved",
        quote_snapshot={
            "quote_id": "quote-a", "tenant_id": "tenant-a",
            "contact_id": "contact-a", "status": "approved",
            "approved_at": "2026-08-26T00:00:00",
            "currency": "USD", "subtotal_cents": 1800,
            "discount_cents": 100, "tax_cents": 50, "total_cents": 1750,
            "credit_terms_days": 30,
        },
        contact_snapshot={
            "profile_id": "profile-a", "tenant_id": "tenant-a",
            "contact_id": "contact-a", "user_id": "user-a",
        },
        lines=[order_authority.B2bQuoteLineIn(
            tenant_id="tenant-a", quote_id="quote-a", product_id="product-a",
            product_name="Widget", qty=2, unit_price_cents=900,
            line_total_cents=1800)],
        currency="USD", subtotal_cents=1800, discount_cents=100,
        tax_cents=50, total_cents=1750, credit_terms_days=30,
        idempotency_key="handoff-a")

    created = await order_authority.create_b2b_order_from_quote(
        req, db=db_session)
    replay = await order_authority.create_b2b_order_from_quote(
        req, db=db_session)
    assert created["status"] == "pending_payment"
    assert created["payment_status"] == "invoice_pending"
    assert replay["deduplicated"] is True
    assert len((await db_session.scalars(select(Order))).all()) == 1
    assert len(reservations) == 1
    handoff = await db_session.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.idempotency_key == "handoff-a"))
    assert handoff.status == "completed"

    second = req.model_copy(update={
        "tenant_id": "tenant-b", "quote_id": "quote-b",
        "contact_id": "contact-b",
        "quote_snapshot": {
            **req.quote_snapshot, "tenant_id": "tenant-b",
            "quote_id": "quote-b", "contact_id": "contact-b",
        },
        "contact_snapshot": {
            **req.contact_snapshot, "tenant_id": "tenant-b",
            "contact_id": "contact-b",
        },
        "lines": [req.lines[0].model_copy(update={
            "tenant_id": "tenant-b", "quote_id": "quote-b",
        })],
    })
    await order_authority.create_b2b_order_from_quote(second, db=db_session)
    orders = (await db_session.scalars(select(Order))).all()
    assert len(orders) == 2
    assert len({row.checkout_idempotency_key for row in orders}) == 2


async def test_compensating_receipt_releases_before_retrying_reservation(
        db_session, monkeypatch):
    calls = []
    fail_release_once = True

    async def stock(lines, *, tenant_id, release=False,
                    idempotency_key="", db=None):
        nonlocal fail_release_once
        calls.append({"release": release, "key": idempotency_key,
                      "lines": lines})
        if release and fail_release_once:
            fail_release_once = False
            raise HTTPException(503, "catalog temporarily unavailable")
        return {"ok": True}

    monkeypatch.setattr(order_authority.catalog_client, "adjust_stock", stock)
    req = order_authority.B2bApprovedQuoteIn(
        tenant_id="tenant-a", quote_id="quote-a", contact_id="contact-a",
        quote_status="approved",
        quote_snapshot={
            "quote_id": "quote-a", "tenant_id": "tenant-a",
            "contact_id": "contact-a", "status": "approved",
            "approved_at": "2026-08-26T00:00:00", "currency": "USD",
            "subtotal_cents": 100, "discount_cents": 0, "tax_cents": 0,
            "total_cents": 100, "credit_terms_days": 0,
        },
        contact_snapshot={"profile_id": "profile-a", "tenant_id": "tenant-a",
                          "contact_id": "contact-a"},
        lines=[order_authority.B2bQuoteLineIn(
            tenant_id="tenant-a", quote_id="quote-a", product_id="product-a",
            qty=1, unit_price_cents=100, line_total_cents=100)],
        currency="USD", subtotal_cents=100, discount_cents=0, tax_cents=0,
        total_cents=100, credit_terms_days=0, idempotency_key="handoff-comp")
    handoff = B2bOrderHandoff(
        tenant_id=req.tenant_id, idempotency_key=req.idempotency_key,
        request_hash=order_authority._b2b_request_hash(req),
        quote_id=req.quote_id, contact_id=req.contact_id, attempt=1,
        status="compensating", stock_lines=[{
            "product_id": "product-a", "variant_id": "", "qty": 1,
        }], last_error="Order creation failed")
    db_session.add(handoff)
    await db_session.commit()

    with pytest.raises(HTTPException):
        await order_authority.create_b2b_order_from_quote(
            req, db=db_session)
    assert (await db_session.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.id == handoff.id))).status == "compensating"

    result = await order_authority.create_b2b_order_from_quote(
        req, db=db_session)
    assert result["status"] == "pending_payment"
    assert calls[0]["release"] is True and calls[1]["release"] is True
    assert calls[0]["key"] == calls[1]["key"]
    assert calls[0]["key"].endswith(":release")
    assert calls[2]["release"] is False
    assert calls[0]["key"] != calls[2]["key"]
    assert (await db_session.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.id == handoff.id))).status == "completed"


async def test_subscription_bill_replay_failure_and_period_binding(db_session):
    due_at = datetime(2026, 1, 31, 12, 0, 0)
    await _active_contact(
        db_session, tenant_id="tenant-sub", contact_id="contact-sub")
    db_session.add(CustomerProfile(
        id="profile-sub", tenant_id="tenant-sub", contact_id="contact-sub",
        user_id="user-sub", tier="gold"))
    await db_session.flush()
    subscription = await service.create_subscription(
        db_session, tenant_id="tenant-sub", contact_id="contact-sub",
        product_id="product-sub", quantity=2, interval="month",
        next_billing_at=due_at)

    class Catalog:
        async def product(self, *, tenant_id, product_id):
            return {"id": product_id, "tenant_id": tenant_id, "name": "Plan",
                    "active": True, "price_cents": 125, "currency": "USD"}

        async def variants(self, **kwargs):
            return []

    class Order:
        def __init__(self):
            self.fail = True
            self.calls = []

        async def create_order_from_subscription_invoice(self, payload):
            self.calls.append(payload)
            if self.fail:
                raise HTTPException(503, "order unavailable")
            return {"order_id": "sub-order", "status": "pending_payment",
                    "payment_provider": "invoice"}

    order = Order()
    with pytest.raises(HTTPException):
        await service.bill_subscription(
            db_session, tenant_id="tenant-sub", subscription_id=subscription.id,
            idempotency_key="sub-bill-1", now=due_at + timedelta(days=1),
            catalog_authority=Catalog(), order_authority=order)
    await db_session.refresh(subscription)
    assert subscription.next_billing_at == due_at
    failed = await db_session.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.idempotency_key == "sub-bill-1"))
    assert failed.status == "failed" and failed.attempt == 1
    with pytest.raises(ValueError, match="already claimed"):
        await service.bill_subscription(
            db_session, tenant_id="tenant-sub", subscription_id=subscription.id,
            idempotency_key="different-key", now=due_at + timedelta(days=1),
            catalog_authority=Catalog(), order_authority=order)

    order.fail = False
    created = await service.bill_subscription(
        db_session, tenant_id="tenant-sub", subscription_id=subscription.id,
        idempotency_key="sub-bill-1", now=due_at + timedelta(days=1),
        catalog_authority=Catalog(), order_authority=order)
    replay = await service.bill_subscription(
        db_session, tenant_id="tenant-sub", subscription_id=subscription.id,
        idempotency_key="sub-bill-1", now=due_at + timedelta(days=2),
        catalog_authority=Catalog(), order_authority=order)
    assert created["order_id"] == replay["order_id"] == "sub-order"
    assert replay["deduplicated"] is True
    assert len(order.calls) == 2
    assert order.calls[-1]["variant_snapshot"] == {}
    await db_session.refresh(subscription)
    assert subscription.last_billed_at == due_at + timedelta(days=1)
    assert subscription.next_billing_at == datetime(2026, 2, 28, 12, 0, 0)
    receipt = await db_session.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.idempotency_key == "sub-bill-1"))
    assert receipt.status == "completed" and receipt.attempt == 2


async def test_subscription_order_authority_replays_one_period(
        db_session, monkeypatch):
    calls = []

    async def reserve(lines, *, tenant_id, release=False,
                      idempotency_key="", db=None):
        calls.append((tenant_id, release, idempotency_key))
        return {"ok": True}

    monkeypatch.setattr(order_authority.catalog_client, "adjust_stock", reserve)
    period = "2026-01-31T12:00:00"
    key = order_authority._subscription_order_checkout_key(
        "tenant-sub", "subscription-a", period)
    req = order_authority.SubscriptionInvoiceIn(
        tenant_id="tenant-sub", subscription_id="subscription-a",
        billing_period_key=period, contact_id="contact-sub",
        subscription_snapshot={
            "subscription_id": "subscription-a", "tenant_id": "tenant-sub",
            "billing_period_key": period, "status": "active",
            "product_id": "product-sub", "variant_id": "", "quantity": 2,
        },
        contact_snapshot={"profile_id": "profile-sub", "tenant_id": "tenant-sub",
                          "contact_id": "contact-sub"},
        product_snapshot={"id": "product-sub", "tenant_id": "tenant-sub",
                          "name": "Plan", "active": True,
                          "price_cents": 125, "currency": "USD"},
        lines=[order_authority.SubscriptionInvoiceLineIn(
            product_id="product-sub", qty=2, unit_price_cents=125,
            line_total_cents=250)],
        currency="USD", subtotal_cents=250, discount_cents=0, tax_cents=0,
        total_cents=250, idempotency_key=key)
    first = await order_authority.create_subscription_invoice(req, db=db_session)
    replay = await order_authority.create_subscription_invoice(req, db=db_session)
    assert first["status"] == replay["status"] == "pending_payment"
    assert replay["deduplicated"] is True
    assert len(calls) == 1
    assert len((await db_session.scalars(select(Order))).all()) == 1
    handoff = await db_session.scalar(select(SubscriptionOrderHandoff).where(
        SubscriptionOrderHandoff.subscription_id == "subscription-a"))
    assert handoff.status == "completed"


@pytest.mark.parametrize("product", [
    # A missing active flag is not an affirmative Catalog response.
    {"id": "product-sub", "tenant_id": "tenant-sub", "name": "Plan",
     "price_cents": 125, "currency": "USD"},
    # Required product identity/pricing display fields are also fail-closed.
    {"id": "product-sub", "tenant_id": "tenant-sub", "active": True,
     "price_cents": 125, "currency": "USD"},
    {"id": "product-sub", "name": "Plan", "active": True,
     "price_cents": 125, "currency": "USD"},
])
async def test_subscription_catalog_snapshot_missing_fields_fails_closed(
        db_session, product):
    due_at = datetime(2026, 1, 31, 12, 0, 0)
    await _active_contact(
        db_session, tenant_id="tenant-sub", contact_id="contact-sub")
    db_session.add(CustomerProfile(
        id="profile-sub", tenant_id="tenant-sub", contact_id="contact-sub",
        user_id="user-sub", tier="gold"))
    await db_session.flush()
    subscription = await service.create_subscription(
        db_session, tenant_id="tenant-sub", contact_id="contact-sub",
        product_id="product-sub", quantity=1, interval="month",
        next_billing_at=due_at)

    class Catalog:
        async def product(self, **kwargs):
            return dict(product)

        async def variants(self, **kwargs):
            return []

    class Order:
        calls = 0

        async def create_order_from_subscription_invoice(self, payload):
            self.calls += 1
            return {"order_id": "must-not-exist", "status": "pending_payment",
                    "payment_provider": "invoice"}

    with pytest.raises(ValueError):
        await service.bill_subscription(
            db_session, tenant_id="tenant-sub", subscription_id=subscription.id,
            idempotency_key="missing-fields", now=due_at + timedelta(days=1),
            catalog_authority=Catalog(), order_authority=Order())
    await db_session.refresh(subscription)
    assert subscription.next_billing_at == due_at
    assert subscription.last_billed_at is None
    assert await db_session.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.subscription_id == subscription.id)) is None


async def test_subscription_variant_catalog_active_is_fail_closed(db_session):
    due_at = datetime(2026, 1, 31, 12, 0, 0)
    await _active_contact(
        db_session, tenant_id="tenant-variant", contact_id="contact-variant")
    db_session.add(CustomerProfile(
        id="profile-variant", tenant_id="tenant-variant",
        contact_id="contact-variant", user_id="user-variant", tier="gold"))
    await db_session.flush()
    subscription = await service.create_subscription(
        db_session, tenant_id="tenant-variant", contact_id="contact-variant",
        product_id="product-variant", variant_id="variant-a", quantity=1,
        interval="month", next_billing_at=due_at)

    class Catalog:
        async def product(self, **kwargs):
            return {"id": "product-variant", "tenant_id": "tenant-variant",
                    "name": "Plan", "active": True, "price_cents": 125,
                    "currency": "USD"}

        async def variants(self, **kwargs):
            return [{"id": "variant-a", "tenant_id": "tenant-variant",
                     "product_id": "product-variant", "sku": "SKU-A",
                     "price_cents": 125}]  # active is deliberately absent

    with pytest.raises(ValueError, match="variant"):
        await service.bill_subscription(
            db_session, tenant_id="tenant-variant",
            subscription_id=subscription.id, idempotency_key="variant-missing-active",
            now=due_at + timedelta(days=1), catalog_authority=Catalog())
    await db_session.refresh(subscription)
    assert subscription.next_billing_at == due_at
    assert await db_session.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.subscription_id == subscription.id)) is None
