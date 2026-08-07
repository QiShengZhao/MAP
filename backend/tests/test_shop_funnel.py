"""#11：下单/支付漏斗埋点 —— 写入 shop_funnel_events，overview 暴露漏斗计数。

注意：tracking_events 是物流轨迹表，不能拿来当转化漏斗；本功能用独立表。
"""
from pathlib import Path

import pytest
from sqlalchemy import select

from app.domain.models import (ShopFunnelEvent, Tenant, User,
                               PLATFORM_TENANT_SLUG)

FUNNEL_EVENTS = (
    "product_view",
    "add_to_cart",
    "begin_checkout",
    "payment_redirect",
    "payment_success",
    "payment_fail",
)


async def _make_admin(client, db_session, email="funnelboss@x.com"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "funnel-boss"})
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _ensure_platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


@pytest.mark.asyncio
async def test_track_endpoint_persists_allowlisted_events(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "product_view",
        "session_id": "sess-test-1",
        "product_id": "prod-1",
        "path": "/shopfront/#/product/prod-1",
    })
    assert r.status_code == 204, r.text
    row = await db_session.scalar(
        select(ShopFunnelEvent).where(
            ShopFunnelEvent.session_id == "sess-test-1"))
    assert row is not None
    assert row.event == "product_view"
    assert row.product_id == "prod-1"


@pytest.mark.asyncio
async def test_track_rejects_unknown_event(client):
    r = await client.post("/v1/shop/track", json={
        "event": "hack_me",
        "session_id": "sess-x",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_overview_includes_funnel_counts(client, db_session):
    pt = await _ensure_platform(db_session)
    h = await _make_admin(client, db_session)
    for name in ("product_view", "product_view", "add_to_cart",
                 "begin_checkout"):
        db_session.add(ShopFunnelEvent(
            tenant_id=pt.id, event=name, session_id="s1",
            path="/shopfront/"))
    await db_session.commit()

    r = await client.get("/v1/platform/overview", headers=h)
    assert r.status_code == 200, r.text
    funnel = r.json()["shop"]["funnel"]
    assert funnel["product_view"] >= 2
    assert funnel["add_to_cart"] >= 1
    assert funnel["begin_checkout"] >= 1
    for name in FUNNEL_EVENTS:
        assert name in funnel


def test_shop_js_emits_funnel_track_calls():
    src = Path("app/static/js/shop.js").read_text(encoding="utf-8")
    assert "function trackFunnel(" in src
    for ev in ("product_view", "add_to_cart", "begin_checkout",
               "payment_redirect"):
        assert ev in src, f"shop.js 未埋点 {ev}"
    assert "/shop/track" in src
