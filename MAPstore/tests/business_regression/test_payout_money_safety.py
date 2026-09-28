"""P0 payout money-safety contracts.

These tests intentionally avoid provider network calls.  They cover the
fail-closed boundary and the currency/account identity decisions that must be
made before a transfer is attempted.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry, SellerPayout
from MAPstore.backend.platform_services import payout_gateway
from MAPstore.backend.platform_services.shop_settlement import request_payout

pytestmark = pytest.mark.asyncio


async def test_payout_requires_currency_for_mixed_available_balances(db_session):
    db_session.add_all([
        SellerLedgerEntry(tenant_id="seller", entry_type="sale", ref_id="sale-usd",
                          amount_cents=1_000, currency="USD"),
        SellerLedgerEntry(tenant_id="seller", entry_type="sale", ref_id="sale-eur",
                          amount_cents=1_000, currency="EUR"),
    ])
    await db_session.commit()

    with pytest.raises(HTTPException, match="currency is required"):
        await request_payout(db_session, "seller", 1_000)

    payout = await request_payout(db_session, "seller", 1_000,
                                  currency="EUR")
    assert payout.currency == "EUR"
    frozen = await db_session.get(SellerPayout, payout.id)
    assert frozen.currency == "EUR"


async def test_production_stub_and_sandbox_never_return_success(monkeypatch):
    monkeypatch.setattr(payout_gateway.settings, "ENV", "production")
    monkeypatch.setattr(payout_gateway.settings, "PAYOUT_PROVIDER", "stub")
    monkeypatch.setattr(payout_gateway.settings, "PAYOUT_SANDBOX", True)
    result = await payout_gateway.get_payout_gateway().payout(
        amount_cents=1, currency="USD", method="bank", account_info="",
        payout_id="p-1", tenant_id="seller")
    assert not result.success
    assert "production" in result.error

    monkeypatch.setattr(payout_gateway.settings, "PAYOUT_SANDBOX", False)
    result = await payout_gateway.get_payout_gateway().payout(
        amount_cents=1, currency="USD", method="bank", account_info="",
        payout_id="p-1", tenant_id="seller")
    assert not result.success

    # Disabling sandbox is an explicit request for a real transfer in every
    # environment.  Staging must not silently fall back to a fake success.
    monkeypatch.setattr(payout_gateway.settings, "ENV", "staging")
    monkeypatch.setattr(payout_gateway.settings, "PAYOUT_PROVIDER", "unknown")
    result = await payout_gateway.get_payout_gateway().payout(
        amount_cents=1, currency="USD", method="bank", account_info="",
        payout_id="p-2", tenant_id="seller")
    assert not result.success
    assert "unsupported payout provider" in result.error


async def test_stripe_payout_requires_connect_account_before_api_call(monkeypatch):
    monkeypatch.setattr(payout_gateway.settings, "STRIPE_SECRET_KEY", "sk_live_test")
    calls = []
    import stripe

    def create(**kwargs):
        calls.append(kwargs)
        return {"id": "po_1"}

    monkeypatch.setattr(stripe.Payout, "create", create)
    gateway = payout_gateway.StripePayoutGateway()
    missing = await gateway.payout(
        amount_cents=1, currency="USD", method="bank", account_info="bank-123",
        payout_id="p-1", tenant_id="seller")
    assert not missing.success
    assert "connected account" in missing.error
    assert calls == []

    success = await gateway.payout(
        amount_cents=1, currency="USD", method="bank", account_info="acct_seller",
        payout_id="p-1", tenant_id="seller")
    assert success.success
    assert success.transfer_status == "pending"
    assert calls[0]["stripe_account"] == "acct_seller"


async def test_provider_acceptance_does_not_mark_payout_paid(
        db_session, monkeypatch):
    from MAPstore.backend.platform_services import shop_settlement

    payout = SellerPayout(tenant_id="seller", amount_cents=100,
                          currency="USD", status="requested")
    db_session.add(payout)
    await db_session.commit()

    class PendingGateway:
        async def payout(self, **kwargs):
            return payout_gateway.PayoutResult(
                success=True, provider="stripe", transaction_id="po_pending",
                transfer_status="pending")

    monkeypatch.setattr(payout_gateway, "get_payout_gateway",
                        lambda: PendingGateway())
    result = await shop_settlement.settle_payout(
        db_session, payout, approve=True, admin_note="approved")
    assert result.status == "requested"
    assert result.external_ref == "po_pending"
    assert result.settled_at is None
    assert "等待通道确认" in result.admin_note


async def test_provider_webhook_does_not_require_admin_and_preserves_body(
        client, db_session, monkeypatch):
    """Order's owner callback preserves signed bytes without human admin auth."""
    payout = SellerPayout(tenant_id="seller", amount_cents=100,
                          currency="USD", external_ref="po_webhook")
    db_session.add(payout)
    await db_session.commit()

    seen = {}

    class VerifiedGateway:
        def verify_webhook(self, payload, signature):
            seen["payload"] = payload
            seen["signature"] = signature
            return {"id": "evt_webhook", "external_ref": "po_webhook",
                    "status": "paid"}

    monkeypatch.setattr(
        "MAPstore.backend.platform_services.payout_gateway.gateway_for_provider",
        lambda provider: VerifiedGateway())
    raw = b'{"provider":"stripe","data":{"object":{"id":"po_webhook"}}}'
    response = await client.post(
        "/internal/platform-admin/payouts/webhook", content=raw,
        headers={"x-payout-provider": "stripe", "stripe-signature": "sig"})
    assert response.status_code == 200, response.text
    assert seen == {"payload": raw, "signature": "sig"}
    assert response.json()["updated"] is True


async def test_unsigned_payout_webhook_is_rejected_in_production(client, monkeypatch):
    monkeypatch.setattr(payout_gateway.settings, "ENV", "production")
    monkeypatch.setattr(payout_gateway.settings, "PAYOUT_SANDBOX", True)
    response = await client.post(
        "/internal/platform-admin/payouts/webhook",
        json={"provider": "stripe", "external_ref": "po_1", "status": "paid"})
    assert response.status_code == 400
