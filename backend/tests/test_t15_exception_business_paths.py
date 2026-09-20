"""Real owner-service paths for T15 exception signal wiring."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy import select

from thor.domain.models import TenantMember, User
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from thor_platform.observability.t15_signal_outbox import T15SignalOutbox
from thor_platform import db as db_mod
from MAPstore.services.shop_erp.storefront_internal_api import (
    StorefrontPublishIn,
    storefront_publish,
)
from MAPstore.services.shop_erp.storefront_publishing import save_draft
from test_shop_tax_api import _setup
from test_shop_round6 import _register


pytestmark = pytest.mark.asyncio


def _t15_records(caplog):
    return [record for record in caplog.records
            if record.name == "shop.t15.exceptions"]


async def test_real_quote_route_emits_shipping_failure_but_not_success(
        client, db_session, caplog):
    _, _, product = await _setup(db_session)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        success = await client.get("/v1/shop/quote", params={
            "product_id": product.id, "country": "US", "qty": 1})
        failure = await client.get("/v1/shop/quote", params={
            "product_id": product.id, "country": "CA", "qty": 1})

    assert success.status_code == 200
    assert failure.status_code == 422
    records = _t15_records(caplog)
    assert len(records) == 1
    assert '"error_code":"shipping_quote_failed"' in records[0].message
    assert '"request_id":"' in records[0].message
    assert '"correlation_id":"' in records[0].message
    assert "password" not in records[0].message


async def test_real_quote_route_emits_tax_failure_without_sensitive_detail(
        client, db_session, monkeypatch, caplog):
    _, _, product = await _setup(db_session)

    def fail_tax(*_args, **_kwargs):
        raise RuntimeError("provider_token=do-not-log")

    monkeypatch.setattr(
        "MAPstore.backend.platform_services.shop_tax.compute_tax", fail_tax)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        response = await client.get("/v1/shop/quote", params={
            "product_id": product.id, "country": "US", "qty": 1})

    assert response.status_code == 502
    records = _t15_records(caplog)
    assert len(records) == 1
    assert '"error_code":"tax_quote_failed"' in records[0].message
    assert "provider_token" not in records[0].message
    assert "do-not-log" not in records[0].message


async def test_real_erp_publish_path_emits_only_on_stale_conflict(
        db_session, db_engines, monkeypatch, caplog):
    # This direct owner-path test must model the same split-service boundary
    # as the real ERP route.  Without this binding, tenant_session_for(ERP,
    # ...) falls back to the module-level test URL and opens a different
    # in-memory database with no ERP tables; that masks the owner transaction
    # contract and turns a valid audit write into a misleading write_failed.
    factories = {
        name: async_sessionmaker(engine, expire_on_commit=False)
        for name, engine in db_engines.items()
    }
    monkeypatch.setattr(db_mod, "session_maker", lambda name: factories[name])

    from test_storefront_publishing import _page, _modules
    from thor.platform.infra.trace import reset_trace_id, set_trace_id

    page = await _page(db_session)
    draft = await save_draft(
        db_session, tenant_id="store-a", page_id=page.id, base_revision=0,
        schema_version=1, template="product_grid", modules=_modules(),
        context="merchant", actor_id="operator-a")
    await db_session.commit()
    token = set_trace_id("t15-publish-request")
    try:
        with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
            first = await storefront_publish(
                page_id=page.id,
                req=StorefrontPublishIn(draft_revision=draft["revision"],
                                        expected_published_revision=0),
                tenant_id="store-a", context="merchant", actor_id="operator-a",
                db=db_session)
            with pytest.raises(Exception) as stale:
                await storefront_publish(
                    page_id=page.id,
                    req=StorefrontPublishIn(draft_revision=draft["revision"],
                                            expected_published_revision=0),
                    tenant_id="store-a", context="merchant", actor_id="operator-a",
                    db=db_session)
            with pytest.raises(Exception) as failed:
                await storefront_publish(
                    page_id=page.id,
                    req=StorefrontPublishIn(draft_revision=999,
                                            expected_published_revision=1),
                    tenant_id="store-a", context="invalid", actor_id="operator-a",
                    db=db_session)
    finally:
        reset_trace_id(token)

    assert first["published_revision"] == 1
    assert getattr(stale.value, "status_code", None) == 409
    assert getattr(failed.value, "status_code", None) == 422
    records = _t15_records(caplog)
    assert len(records) == 2
    messages = [record.message for record in records]
    assert any('"error_code":"storefront_publish_conflict"' in message
               for message in messages)
    assert any('"error_code":"storefront_publish_failed"' in message
               for message in messages)
    assert all('"tenant_id":"store-a"' in message for message in messages)
    assert all("operator-a" not in message for message in messages)
    audit_result = await db_session.scalars(select(ErpAuditEvent).where(
        ErpAuditEvent.tenant_id == "store-a",
        ErpAuditEvent.action.in_(
            ["t15.exception.storefront_publish_conflict",
             "t15.exception.storefront_publish_failed"])))
    audit_rows = audit_result.all()
    assert {row.action for row in audit_rows} == {
        "t15.exception.storefront_publish_conflict",
        "t15.exception.storefront_publish_failed",
    }
    assert all(row.actor_id == "operator-a" for row in audit_rows)
    assert all(row.actor_kind == "user" for row in audit_rows)
    assert all(row.metadata_json["schema"] == "shop.t15.exception.v1"
               for row in audit_rows)
    outbox_rows = (await db_session.scalars(select(T15SignalOutbox).where(
        T15SignalOutbox.tenant_id == "store-a",
        T15SignalOutbox.signal_kind.in_(
            ["storefront_publish_conflict", "storefront_publish_failure"])))
                   ).all()
    assert {row.signal_kind for row in outbox_rows} == {
        "storefront_publish_conflict", "storefront_publish_failure",
    }
    assert all(row.dispatch_state == "pending" for row in outbox_rows)


async def test_erp_publish_failure_rolls_back_business_session_but_keeps_t15_receipts(
        db_session, db_engines, monkeypatch):
    factories = {
        name: async_sessionmaker(engine, expire_on_commit=False)
        for name, engine in db_engines.items()
    }
    monkeypatch.setattr(db_mod, "session_maker", lambda name: factories[name])

    from test_storefront_publishing import _page
    from MAPstore.services.shop_erp import storefront_publishing

    page = await _page(db_session)
    page_id = page.id
    original_title = page.title
    await db_session.commit()

    async def dirty_failure(*_args, **_kwargs):
        page.title = "must-not-commit"
        db_session.add(page)
        raise RuntimeError("simulated publish failure")

    monkeypatch.setattr(storefront_publishing, "publish_draft", dirty_failure)
    with pytest.raises(RuntimeError, match="simulated publish failure"):
        await storefront_publish(
            page_id=page_id,
            req=StorefrontPublishIn(draft_revision=1,
                                    expected_published_revision=0),
            tenant_id="store-dirty", context="merchant", actor_id="operator-a",
            db=db_session)

    persisted_page = await db_session.scalar(
        select(type(page)).where(type(page).id == page_id))
    assert persisted_page.title == original_title
    audit_rows = (await db_session.scalars(select(ErpAuditEvent).where(
        ErpAuditEvent.tenant_id == "store-dirty",
        ErpAuditEvent.action == "t15.exception.storefront_publish_failed"))).all()
    outbox_rows = (await db_session.scalars(select(T15SignalOutbox).where(
        T15SignalOutbox.tenant_id == "store-dirty",
        T15SignalOutbox.signal_kind == "storefront_publish_failure"))).all()
    assert len(audit_rows) == 1
    assert len(outbox_rows) == 1
    assert outbox_rows[0].dispatch_state == "pending"


async def test_real_pay_route_emits_unknown_status_on_provider_failure(
        client, db_session, monkeypatch, caplog):
    from MAPstore.backend.platform_services.payment import PaymentError

    credentials, headers = await _register(
        client, "t15-payment-buyer@example.com", "t15-payment-buyer")
    user = await db_session.scalar(select(User).where(
        User.email == credentials["email"]))
    membership = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == user.id))
    order = Order(
        tenant_id=membership.tenant_id, seller_tenant_id="merchant-pay",
        user_id=user.id, order_no="T15-PAY-UNKNOWN", status="pending_payment",
        currency="USD", subtotal_cents=1000, total_cents=1000,
        payment_provider="stripe", stripe_session_id="cs-t15-unknown")
    db_session.add(order)
    await db_session.commit()

    class FailingProvider:
        async def retrieve(self, _session_id):
            raise PaymentError("authorization=do-not-log")

    async def failing_provider(_db, _provider):
        return FailingProvider()

    monkeypatch.setattr(
        "MAPstore.backend.platform_services.payment.get_payment_provider",
        failing_provider)
    request_headers = {**headers, "X-Request-Id": "t15-payment-retry"}
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        response = await client.post(f"/v1/shop/orders/{order.id}/pay",
                                     headers=request_headers)
        retry = await client.post(f"/v1/shop/orders/{order.id}/pay",
                                  headers=request_headers)

    assert response.status_code == 502
    assert retry.status_code == 502
    records = _t15_records(caplog)
    assert len(records) == 1
    assert '"error_code":"payment_status_unknown"' in records[0].message
    assert '"tenant_id":"' in records[0].message
    assert "authorization" not in records[0].message
    assert "cs-t15-unknown" not in records[0].message
