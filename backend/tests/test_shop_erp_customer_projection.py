from sqlalchemy import select

from MAPstore.backend.domain.erp_models import CrmContact, CrmInteraction
from MAPstore.services.shop_erp import customer_sync


async def test_order_customer_projection_is_idempotent_and_tracks_refunds(
        db_session, monkeypatch):
    orders = [{
        "id": "order-1", "order_no": "MAP-1", "user_id": "user-1",
        "guest_email": "", "status": "partially_refunded",
        "currency": "USD", "total_cents": 12500, "refunded_cents": 2500,
        "address": {"name": "Alice", "phone": "+1", "country": "US"},
        "created_at": "2026-08-26T01:02:03", "updated_at": "2026-08-26T02:00:00",
    }]

    async def fake_orders(tenant_id, **kwargs):
        assert tenant_id == "seller-1"
        return orders

    async def fake_user(user_id, db=None):
        return {"id": user_id, "email": "ALICE@example.com",
                "display_name": "Alice", "exists": True}

    monkeypatch.setattr(customer_sync.erp_order_client, "tenant_orders", fake_orders)
    monkeypatch.setattr(customer_sync.platform_client, "user_brief", fake_user)

    first = await customer_sync.sync_storefront_customers(db_session, "seller-1")
    second = await customer_sync.sync_storefront_customers(db_session, "seller-1")
    assert first["contacts_created"] == 1
    assert second["contacts_created"] == 0

    contacts = (await db_session.scalars(select(CrmContact))).all()
    interactions = (await db_session.scalars(select(CrmInteraction))).all()
    assert len(contacts) == len(interactions) == 1
    assert contacts[0].email == "alice@example.com"
    assert contacts[0].order_count == 1
    assert contacts[0].lifetime_value_cents == 10_000
    assert contacts[0].tags == ["shop_customer"]
    assert "MAP-1" in interactions[0].summary
    assert "退款 25.00" in interactions[0].summary


async def test_customer_projection_skips_orders_without_customer_identity(
        db_session, monkeypatch):
    async def fake_orders(tenant_id, **kwargs):
        return [{"id": "anonymous", "order_no": "MAP-2", "user_id": "",
                 "guest_email": "", "status": "pending_payment",
                 "address": {}, "created_at": "2026-08-26T01:02:03"}]

    async def fake_user(user_id, db=None):
        raise AssertionError("guest order must not resolve an empty user id")

    monkeypatch.setattr(customer_sync.erp_order_client, "tenant_orders", fake_orders)
    monkeypatch.setattr(customer_sync.platform_client, "user_brief", fake_user)
    result = await customer_sync.sync_storefront_customers(db_session, "seller-1")
    assert result["customers_seen"] == 0
    assert not (await db_session.scalars(select(CrmContact))).all()


async def test_one_profile_rpc_failure_does_not_drop_guest_customers(
        db_session, monkeypatch):
    from fastapi import HTTPException

    async def fake_orders(tenant_id, **kwargs):
        return [
            {"id": "registered", "order_no": "MAP-3", "user_id": "u-bad",
             "guest_email": "", "status": "paid", "total_cents": 1000,
             "address": {}, "created_at": "2026-08-26T01:02:03"},
            {"id": "guest", "order_no": "MAP-4", "user_id": "",
             "guest_email": "guest@example.com", "status": "paid",
             "total_cents": 2500, "address": {"name": "Guest"},
             "created_at": "2026-08-26T01:03:03"},
        ]

    async def failed_profile(user_id, db=None):
        raise HTTPException(503, "platform cold start")

    monkeypatch.setattr(customer_sync.erp_order_client, "tenant_orders", fake_orders)
    monkeypatch.setattr(customer_sync.platform_client, "user_brief", failed_profile)
    result = await customer_sync.sync_storefront_customers(db_session, "seller-1")
    assert result["customers_seen"] == 1
    contact = await db_session.scalar(select(CrmContact))
    assert contact and contact.email == "guest@example.com"
    assert contact.lifetime_value_cents == 2500
