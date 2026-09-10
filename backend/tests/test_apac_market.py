"""批次 E · E1-E4 亚太市场服务验收。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.e1_notifications import (
    NotificationMessage, NotificationPreference, NotificationProvider)
from MAPstore.backend.domain.e2_customers import (
    CustomerPointsLedger, CustomerProfile, CustomerStoreCredit,
    CustomerSubscription)
from MAPstore.backend.domain.e3_b2b import B2bPriceTier, B2bQuoteRequest
from MAPstore.backend.domain.e4_apac import (
    ApacCarrierRoute, ApacSetupRequest, ApacTaxRule, PaymentMethod)
from MAPstore.backend.domain.erp_models import CrmContact
from MAPstore.services.shop_erp import apac_market as apac

pytestmark = pytest.mark.asyncio

TENANT = "tenant-e"


async def _active_contact(db_session, *, tenant_id: str = TENANT,
                          contact_id: str = "c1") -> None:
    db_session.add(CrmContact(
        id=contact_id, tenant_id=tenant_id,
        name="APAC membership fixture", email=f"{contact_id}@example.test"))
    await db_session.flush()


async def test_notification_preferences_and_idempotent_enqueue(db_session):
    await apac.register_provider(
        db_session, tenant_id=TENANT, code="line-main", channel="line",
        enabled=True)
    await apac.set_preference(
        db_session, tenant_id=TENANT, user_id="u1", channel="line",
        enabled=True)
    rows = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u1", subject="Hi",
        body="Hello", idempotency_key="ntf-1")
    assert len(rows) == 1
    rows2 = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u1", subject="Hi",
        body="Hello", idempotency_key="ntf-1")
    assert len(rows2) == 1


async def test_multi_channel_enqueue_fans_out_and_stays_idempotent(db_session):
    """B-E-1：同一通知按用户偏好同时发 line + whatsapp 两个通道，
    两行都要落地（不因为共用 idempotency_key 撞唯一键），且重放不重复。"""
    await apac.register_provider(
        db_session, tenant_id=TENANT, code="line-main", channel="line",
        enabled=True)
    await apac.register_provider(
        db_session, tenant_id=TENANT, code="wa-main", channel="whatsapp",
        enabled=True)
    await apac.set_preference(
        db_session, tenant_id=TENANT, user_id="u2", channel="line",
        enabled=True)
    await apac.set_preference(
        db_session, tenant_id=TENANT, user_id="u2", channel="whatsapp",
        enabled=True)

    rows = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u2", subject="Ship",
        body="Shipped", idempotency_key="ntf-multi-1")
    assert {r.channel for r in rows} == {"line", "whatsapp"}

    replay = await apac.enqueue_notification(
        db_session, tenant_id=TENANT, user_id="u2", subject="Ship",
        body="Shipped", idempotency_key="ntf-multi-1")
    assert {r.channel for r in replay} == {"line", "whatsapp"}
    assert {r.id for r in replay} == {r.id for r in rows}  # 没造新行


async def test_points_and_store_credit_ledgers(db_session):
    await _active_contact(db_session)
    profile = await apac.adjust_points(
        db_session, tenant_id=TENANT, contact_id="c1", delta=10,
        idempotency_key="pts-1")
    assert profile.points_balance == 10
    await apac.adjust_store_credit(
        db_session, tenant_id=TENANT, contact_id="c1", amount_cents=500,
        idempotency_key="credit-1")
    assert profile.store_credit_cents == 500
    with pytest.raises(ValueError, match="insufficient store credit"):
        await apac.adjust_store_credit(
            db_session, tenant_id=TENANT, contact_id="c1", amount_cents=-600,
            idempotency_key="credit-2")


async def test_subscription_transition(db_session):
    await _active_contact(db_session)
    sub = await apac.create_subscription(
        db_session, tenant_id=TENANT, contact_id="c1", product_id="p1",
        interval="month")
    assert sub.status == "active"
    await apac.transition_subscription(db_session, subscription_id=sub.id,
                                       action="pause")
    assert sub.status == "paused"
    with pytest.raises(ValueError, match="invalid subscription transition"):
        await apac.transition_subscription(db_session, subscription_id=sub.id,
                                           action="expire")


async def test_b2b_quote_moq_and_approval(db_session):
    await _active_contact(db_session)
    await apac.upsert_price_tier(
        db_session, tenant_id=TENANT, product_id="p1", min_qty=10,
        unit_price_cents=900)
    quote = await apac.create_quote(
        db_session, tenant_id=TENANT, contact_id="c1",
        lines=[{"product_id": "p1", "qty": 10}], moq=10)
    assert quote.total_cents == 9000
    with pytest.raises(ValueError, match="below MOQ"):
        await apac.create_quote(
            db_session, tenant_id=TENANT, contact_id="c1",
            lines=[{"product_id": "p1", "qty": 5}], moq=10)
    await apac.submit_quote(db_session, quote_id=quote.id)
    await apac.approve_quote(db_session, quote_id=quote.id, approved_by="op")
    assert quote.status == "approved"


async def test_apac_payment_tax_carrier(db_session, client):
    # E4 money/tax configuration is Order-owned.  ``client`` supplies the
    # split-service ASGI mesh so this exercises the real owner RPC contract;
    # the ERP session is deliberately not accepted as a cross-database fallback.
    await apac.register_payment_method(
        db_session, tenant_id=TENANT, code="paynow", countries=["SG"],
        currencies=["SGD"])
    methods = await apac.list_payment_methods(
        db_session, tenant_id=TENANT, country="SG", usable_only=False)
    assert [m.code for m in methods] == ["paynow"]

    await apac.upsert_apac_tax_rule(
        db_session, tenant_id=TENANT, country="SG", regime="sg_gst",
        rate_bps=900)
    rate = await apac.effective_tax_rate(
        db_session, tenant_id=TENANT, country="SG", amount_cents=10000)
    assert rate == 900

    await apac.upsert_carrier_route(
        db_session, tenant_id=TENANT, country="SG", carrier_code="ninja",
        service_level="standard", cod_supported=True)
    routes = await apac.route_carrier(
        db_session, tenant_id=TENANT, country="SG", cod=True,
        available_only=False)
    assert [r.carrier_code for r in routes] == ["ninja"]


async def test_apac_setup_schema_and_validation_are_agent_friendly():
    schema = apac.apac_setup_schema()
    assert schema["version"] == "1"
    assert "providers" in schema["properties"]
    errors = apac.validate_apac_setup({
        "providers": [{"code": "line", "channel": "unknown"}],
        "payment_methods": [{"code": "unknown"}],
    })
    assert any("channel" in error for error in errors)
    assert any("payment_methods" in error for error in errors)


async def test_apac_setup_applies_all_sections_idempotently(db_session, client):
    # Payment/tax rows below must cross the Order owner boundary even though
    # the focused fixture seeds every logical database for assertions.
    await _active_contact(db_session)
    config = {
        "providers": [{"code": "line-main", "channel": "line"}],
        "preferences": [{"user_id": "u1", "channel": "line"}],
        "customer_profiles": [{"contact_id": "c1", "tier": "silver"}],
        "price_tiers": [{"product_id": "p1", "min_qty": 10,
                          "unit_price_cents": 900}],
        "payment_methods": [{"code": "paynow", "countries": ["SG"]}],
        "tax_rules": [{"country": "SG", "regime": "sg_gst",
                        "rate_bps": 900}],
        "carrier_routes": [{"country": "SG", "carrier_code": "ninja"}],
    }
    first = await apac.configure_apac_setup(
        support_db=db_session, catalog_db=db_session, order_db=db_session,
        tenant_id=TENANT, config=config, dry_run=False)
    second = await apac.configure_apac_setup(
        support_db=db_session, catalog_db=db_session, order_db=db_session,
        tenant_id=TENANT, config=config, dry_run=False)
    assert first["ok"] is True
    assert second["ok"] is True
    assert first["counts"] == second["counts"]
    assert first["counts"] == {
        "providers": 1, "preferences": 1, "customer_profiles": 1,
        "price_tiers": 1, "payment_methods": 1, "tax_rules": 1,
        "carrier_routes": 1,
    }


async def test_apac_setup_http_contract_is_previewable(client):
    from test_shop import _register

    _, headers = await _register(client, "e-setup-api@x.com", "e-setup-api")
    schema = await client.get("/v1/erp/apac/setup/schema", headers=headers)
    assert schema.status_code == 200, schema.text
    assert schema.json()["version"] == "1"

    preview = await client.post(
        "/v1/erp/apac/setup", headers=headers, json={
            "mode": "preview", "request_id": "setup-preview-1",
            "providers": [{"code": "line", "channel": "line"}],
            "payment_methods": [{"code": "paynow", "countries": ["SG"]}],
        })
    assert preview.status_code == 200, preview.text
    assert preview.json()["mode"] == "preview"
    assert preview.json()["counts"]["providers"] == 1


async def test_apac_unavailable_payment_and_carrier_options_are_not_usable(
        db_session, client):
    """Registry declarations must not masquerade as live integrations."""
    await apac.register_payment_method(
        db_session, tenant_id=TENANT, code="paynow", countries=["SG"],
        currencies=["SGD"])
    declared = await apac.list_payment_methods(
        db_session, tenant_id=TENANT, country="SG", usable_only=False)
    assert declared[0].availability == "provider_not_bound"
    assert declared[0].available is False
    assert await apac.list_payment_methods(
        db_session, tenant_id=TENANT, country="SG", usable_only=True) == []

    await apac.upsert_carrier_route(
        db_session, tenant_id=TENANT, country="SG", carrier_code="ninja")
    assert await apac.route_carrier(
        db_session, tenant_id=TENANT, country="SG", available_only=True) == []


async def test_apac_card_uses_order_authoritative_payment_route(
        db_session, client, monkeypatch):
    """A registered card is usable only when Order selects live Stripe."""
    from MAPstore.backend.platform_services import payment

    class StripeRoute:
        provider = "stripe"

        def available(self):
            return True

        def supported_methods(self, country):
            assert country == "SG"
            return ["card"]

    async def selected(db, name="", *, country="", currency=""):
        assert name == "" and country == "SG" and currency == "SGD"
        return StripeRoute()

    monkeypatch.setattr(payment, "get_payment_provider", selected)
    saved = await apac.register_payment_method(
        db_session, tenant_id=TENANT, code="card", display_name="Card",
        kind="online", countries=["SG"], currencies=["SGD"],
        config={"provider": "stripe"})
    assert saved.available is True and saved.availability == "routable"

    methods = await apac.list_payment_methods(
        db_session, tenant_id=TENANT, country="SG", currency="SGD")
    assert [(row.code, row.available, row.availability) for row in methods] == [
        ("card", True, "routable")]


async def test_apac_e4_rejects_credentials_and_invalid_tax_claims(db_session):
    with pytest.raises(ValueError, match="not allowed"):
        await apac.register_payment_method(
            db_session, tenant_id=TENANT, code="paynow",
            config={"api_key": "plaintext"})
    with pytest.raises(ValueError, match="does not match"):
        await apac.upsert_apac_tax_rule(
            db_session, tenant_id=TENANT, country="SG", regime="jct",
            rate_bps=900)
    with pytest.raises(ValueError, match="between 0 and 10000"):
        await apac.upsert_apac_tax_rule(
            db_session, tenant_id=TENANT, country="SG", regime="sg_gst",
            rate_bps=10001)


async def test_apac_tax_due_respects_ddu_dap_and_ddp(monkeypatch, db_session):
    async def fake_rate(*args, **kwargs):
        return 900

    monkeypatch.setattr(apac, "effective_tax_rate", fake_rate)
    assert await apac.tax_due_cents(
        db_session, tenant_id=TENANT, country="SG", amount_cents=10_000,
        incoterm="DDU") == 0
    assert await apac.tax_due_cents(
        db_session, tenant_id=TENANT, country="SG", amount_cents=10_000,
        incoterm="DAP") == 0
    with pytest.raises(ValueError, match="authoritative tax quote"):
        await apac.tax_due_cents(
            db_session, tenant_id=TENANT, country="SG", amount_cents=10_000,
            incoterm="DDP")


async def test_apac_setup_request_id_replays_and_rejects_reuse(db_session):
    config = {
        "request_id": "setup-idem-1",
        "providers": [], "preferences": [], "customer_profiles": [],
        "price_tiers": [], "payment_methods": [], "tax_rules": [],
        "carrier_routes": [],
    }
    first = await apac.configure_apac_setup(
        support_db=db_session, catalog_db=db_session, order_db=db_session,
        tenant_id=TENANT, config=config)
    replay = await apac.configure_apac_setup(
        support_db=db_session, catalog_db=db_session, order_db=db_session,
        tenant_id=TENANT, config=config)
    assert replay == first
    changed = {**config, "carrier_routes": [{
        "country": "SG", "carrier_code": "ninja"}]}
    with pytest.raises(ValueError, match="already used"):
        await apac.configure_apac_setup(
            support_db=db_session, catalog_db=db_session, order_db=db_session,
            tenant_id=TENANT, config=changed)


async def test_apac_setup_request_lease_blocks_concurrent_runner_and_recovers(
        db_session):
    """A live claim is single-run; an expired claim is crash-recoverable."""
    config = {
        "request_id": "setup-lease-1",
        "providers": [], "preferences": [], "customer_profiles": [],
        "price_tiers": [], "payment_methods": [], "tax_rules": [],
        "carrier_routes": [],
    }
    db_session.add(ApacSetupRequest(
        tenant_id=TENANT, request_id=config["request_id"],
        request_hash=apac._setup_request_hash(config), status="running",
        claim_token="worker-a", lease_expires_at=datetime.utcnow() + timedelta(
            minutes=5), result={}))
    await db_session.commit()
    with pytest.raises(ValueError, match="already in progress"):
        await apac.configure_apac_setup(
            support_db=db_session, catalog_db=db_session, order_db=db_session,
            tenant_id=TENANT, config=config)

    row = await db_session.scalar(select(ApacSetupRequest).where(
        ApacSetupRequest.tenant_id == TENANT,
        ApacSetupRequest.request_id == config["request_id"]))
    row.lease_expires_at = datetime.utcnow() - timedelta(minutes=1)
    await db_session.commit()
    recovered = await apac.configure_apac_setup(
        support_db=db_session, catalog_db=db_session, order_db=db_session,
        tenant_id=TENANT, config=config)
    assert recovered["ok"] is True
    await db_session.refresh(row)
    assert row.status == "applied"
