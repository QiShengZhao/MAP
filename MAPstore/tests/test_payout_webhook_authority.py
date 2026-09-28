"""Provider callbacks authenticate signed bytes, never a human manager JWT."""
import hashlib
import hmac

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
async def payout_app(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_order import platform_admin_api as module
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "callback-owner-key")
    monkeypatch.setattr(settings, "PAYOUT_WISE_WEBHOOK_SECRET", "fixture-callback-signing-key")
    monkeypatch.setattr(settings, "PAYOUT_SANDBOX", False)
    app = FastAPI()
    app.include_router(module.router)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine)

    async def raw_db():
        async with factory() as db:
            yield db

    # Override only database acquisition, not transport/manager verification.
    # Follow the actual route graph to the owner session dependency.
    for route in app.routes:
        pending = [getattr(route, "dependant", None)]
        while pending:
            dependency = pending.pop()
            if dependency is None:
                continue
            if getattr(dependency.call, "__name__", "") == "get_db_order":
                app.dependency_overrides[dependency.call] = raw_db
            pending.extend(dependency.dependencies)
    try:
        yield app
    finally:
        await engine.dispose()


async def test_signed_callback_does_not_require_a_commerce_manager(payout_app):
    raw = b'{ "event_id": "fixture-event", "external_ref": "fixture-transfer", "status": "pending" }'
    signature = hmac.new(b"fixture-callback-signing-key", raw, hashlib.sha256).hexdigest()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=payout_app), base_url="http://order") as client:
        response = await client.post("/internal/platform-admin/payouts/webhook", content=raw,
            headers={"x-internal-token": "callback-owner-key", "x-payout-provider": "wise",
                     "x-signature-sha256": signature})
    assert response.status_code == 200, response.text
    assert response.json()["ignored"] is True


async def test_invalid_signature_is_not_replaced_by_internal_transport_authority(payout_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=payout_app), base_url="http://order") as client:
        response = await client.post("/internal/platform-admin/payouts/webhook", json={"provider": "wise"},
            headers={"x-internal-token": "callback-owner-key", "x-signature-sha256": "invalid"})
    assert response.status_code == 400, response.text
    assert "signature" in response.text


async def test_other_order_management_routes_still_require_live_human_authority(payout_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=payout_app), base_url="http://order") as client:
        response = await client.get("/internal/platform-admin/payouts", headers={"x-internal-token": "callback-owner-key"})
    assert response.status_code == 401
