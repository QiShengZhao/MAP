"""Focused safety contracts for E2 membership and E3 B2B quotes."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.e2_customers import (
    CustomerPointsLedger,
    CustomerProfile,
    CustomerStoreCredit,
    CustomerSubscription,
)
from MAPstore.backend.domain.e3_b2b import B2bQuoteRequest
from MAPstore.backend.domain.erp_models import CrmContact
from MAPstore.services.shop_erp import membership_b2b as svc
from thor.platform.infra.service_client import CatalogClient


async def _register(client, email: str, tenant: str) -> dict:
    await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd", "tenant_name": tenant,
    })
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd",
    })).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def _create_api_contact(client, headers: dict, email: str) -> str:
    response = await client.post(
        "/v1/erp/crm/contacts", headers=headers,
        json={"name": "Membership fixture", "email": email})
    assert response.status_code == 200, response.text
    return response.json()["contact"]["id"]


async def _active_contacts(db_session, *scopes: tuple[str, str]) -> None:
    for tenant_id, contact_id in scopes:
        db_session.add(CrmContact(
            id=contact_id, tenant_id=tenant_id,
            name="Membership fixture",
            email=f"{tenant_id}-{contact_id}@example.test"))
    await db_session.flush()


async def test_api_uses_strict_routes_and_fail_closed_handoff(
        client, monkeypatch):
    async def product(self, *, tenant_id, product_id, db=None):
        return {
            "id": product_id, "tenant_id": tenant_id, "active": True,
            "name": "Subscription product", "price_cents": 1000,
            "currency": "USD",
        }

    async def variants(self, *, tenant_id, product_ids,
                       include_inactive=True, db=None):
        return []

    monkeypatch.setattr(CatalogClient, "product", product)
    monkeypatch.setattr(CatalogClient, "variants", variants)
    headers = await _register(client, "membership-b2b@x.com", "membership-b2b")
    contact_id = await _create_api_contact(
        client, headers, "membership-contact@x.com")
    body = {
        "contact_id": contact_id, "delta": 10, "reason": "test",
        "idempotency_key": "api-points-1",
    }
    assert (await client.post("/v1/erp/customers/points", headers=headers,
                              json=body)).status_code == 200
    assert (await client.post("/v1/erp/customers/points", headers=headers,
                              json=body)).json()["points_balance"] == 10
    mismatch = {**body, "delta": 11}
    assert (await client.post("/v1/erp/customers/points", headers=headers,
                              json=mismatch)).status_code == 409

    sub = await client.post("/v1/erp/customers/subscriptions", headers=headers,
                            json={"contact_id": contact_id,
                                  "product_id": "product-api",
                                  "next_billing_at": "2026-01-01T00:00:00"})
    assert sub.status_code == 200
    subscription_id = sub.json()["subscription_id"]
    billed = await client.post(
        f"/v1/erp/customers/subscriptions/{subscription_id}/transition",
        headers=headers,
        json={"action": "bill", "idempotency_key": "api-bill-1"})
    # ERP's Catalog snapshot alone is not sufficient: Order re-checks and
    # reserves against its own Catalog authority, which has no such product in
    # this isolated API fixture.  The invoice therefore fails closed.
    assert billed.status_code == 404, billed.text

    assert (await client.put("/v1/erp/b2b/price-tiers", headers=headers,
                             json={"product_id": "product-api", "min_qty": 10,
                                   "unit_price_cents": 900})).status_code == 200
    quote = await client.post("/v1/erp/b2b/quotes", headers=headers, json={
        "contact_id": contact_id, "lines": [{"product_id": "product-api",
        "qty": 10}], "moq": 10, "discount_cents": 100, "tax_cents": 50,
    })
    assert quote.status_code == 200 and quote.json()["total_cents"] == 8950
    quote_id = quote.json()["quote_id"]
    assert (await client.post(f"/v1/erp/b2b/quotes/{quote_id}/submit",
                              headers=headers)).json()["status"] == "submitted"
    assert (await client.post(f"/v1/erp/b2b/quotes/{quote_id}/approve",
                              headers=headers)).json()["status"] == "approved"
    handoff = await client.post(f"/v1/erp/b2b/quotes/{quote_id}/handoff",
                                headers={**headers,
                                         "Idempotency-Key": "api-handoff-1"})
    assert handoff.status_code == 404, handoff.text


async def test_api_rejects_unknown_catalog_reference(client, monkeypatch):
    async def missing(self, *, tenant_id, product_id, db=None):
        return None

    monkeypatch.setattr(CatalogClient, "product", missing)
    headers = await _register(client, "membership-missing@x.com",
                              "membership-missing")
    contact_id = await _create_api_contact(
        client, headers, "membership-missing-contact@x.com")
    response = await client.post(
        "/v1/erp/customers/subscriptions", headers=headers,
        json={"contact_id": contact_id, "product_id": "missing"})
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_points_replay_is_idempotent_and_payload_bound(db_session):
    await _active_contacts(
        db_session, ("tenant-a", "contact-a"), ("tenant-b", "contact-b"))
    first = await svc.adjust_points(
        db_session, tenant_id="tenant-a", contact_id="contact-a", delta=25,
        reason="purchase", ref_id="order-a", idempotency_key="points-1")
    replay = await svc.adjust_points(
        db_session, tenant_id="tenant-a", contact_id="contact-a", delta=25,
        reason="purchase", ref_id="order-a", idempotency_key="points-1")
    assert replay.id == first.id
    assert first.points_balance == 25
    assert len((await db_session.scalars(select(CustomerPointsLedger))).all()) == 1

    with pytest.raises(ValueError, match="already used"):
        await svc.adjust_points(
            db_session, tenant_id="tenant-a", contact_id="contact-a", delta=30,
            reason="purchase", ref_id="order-a", idempotency_key="points-1")
    # The same key is valid in another tenant and must not cross tenant state.
    other = await svc.adjust_points(
        db_session, tenant_id="tenant-b", contact_id="contact-b", delta=5,
        idempotency_key="points-1")
    assert other.points_balance == 5


@pytest.mark.asyncio
async def test_store_credit_rejects_negative_and_replays(db_session):
    await _active_contacts(db_session, ("tenant-a", "contact-a"))
    await svc.adjust_store_credit(
        db_session, tenant_id="tenant-a", contact_id="contact-a",
        amount_cents=1000, idempotency_key="credit-1")
    replay = await svc.adjust_store_credit(
        db_session, tenant_id="tenant-a", contact_id="contact-a",
        amount_cents=1000, idempotency_key="credit-1")
    assert replay.store_credit_cents == 1000
    assert len((await db_session.scalars(select(CustomerStoreCredit))).all()) == 1
    with pytest.raises(ValueError, match="insufficient"):
        await svc.adjust_store_credit(
            db_session, tenant_id="tenant-a", contact_id="contact-a",
            amount_cents=-1001, idempotency_key="credit-2")


@pytest.mark.asyncio
async def test_subscription_schedule_never_fakes_billing(db_session):
    await _active_contacts(db_session, ("tenant-a", "contact-a"))
    schedule = datetime.utcnow() + timedelta(days=30)
    row = await svc.create_subscription(
        db_session, tenant_id="tenant-a", contact_id="contact-a",
        product_id="product-a", interval="month", next_billing_at=schedule)
    assert row.status == "active"
    assert row.next_billing_at == schedule
    assert row.last_billed_at is None
    with pytest.raises(svc.BillingAuthorityUnavailable):
        await svc.transition_subscription(
            db_session, tenant_id="tenant-a", subscription_id=row.id,
            action="bill")
    await db_session.refresh(row)
    assert row.status == "active" and row.last_billed_at is None
    assert (await svc.list_due_subscriptions(
        db_session, tenant_id="tenant-a", at=schedule))[0].id == row.id
    with pytest.raises(ValueError, match="not found"):
        await svc.transition_subscription(
            db_session, tenant_id="tenant-b", subscription_id=row.id,
            action="cancel")


@pytest.mark.asyncio
async def test_quote_totals_state_scope_and_fail_closed_handoff(db_session):
    await _active_contacts(db_session, ("tenant-a", "contact-a"))
    await svc.get_or_create_profile(
        db_session, tenant_id="tenant-a", contact_id="contact-a")
    await svc.upsert_price_tier(
        db_session, tenant_id="tenant-a", product_id="product-a", min_qty=10,
        unit_price_cents=900, currency="USD")
    quote = await svc.create_quote(
        db_session, tenant_id="tenant-a", contact_id="contact-a",
        lines=[{"product_id": "product-a", "qty": 10}], currency="USD",
        moq=10, discount_cents=100, tax_cents=50)
    assert (quote.subtotal_cents, quote.total_cents) == (9000, 8950)
    await svc.submit_quote(
        db_session, tenant_id="tenant-a", quote_id=quote.id)
    await svc.approve_quote(
        db_session, tenant_id="tenant-a", quote_id=quote.id,
        approved_by="approver")
    with pytest.raises(svc.QuoteOrderHandoffUnavailable):
        await svc.handoff_quote_to_order(
            db_session, tenant_id="tenant-a", quote_id=quote.id,
            idempotency_key="handoff-1")
    await db_session.refresh(quote)
    assert quote.status == "approved"
    assert (await db_session.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote.id,
        B2bQuoteRequest.tenant_id == "tenant-b"))) is None
