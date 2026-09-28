"""#11：下单/支付漏斗埋点 —— 写入 shop_funnel_events，overview 暴露漏斗计数。

注意：tracking_events 是物流轨迹表，不能拿来当转化漏斗；本功能用独立表。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.commerce_order_models import ShopFunnelEvent, ShopSession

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
        "path": "/store/product/prod-1",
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
async def test_public_track_binds_platform_tenant_before_insert(monkeypatch):
    """RPC 解析平台租户后必须回写 Order 会话的 PostgreSQL RLS 上下文。"""
    from MAPstore.services.shop_order import api

    events: list[tuple] = []

    class FakeDb:
        def add(self, row):
            events.append(("add", type(row).__name__, row.tenant_id))

        async def commit(self):
            events.append(("commit",))

    async def fake_rate_limit(*_args, **_kwargs):
        events.append(("rate_limit",))

    async def fake_platform_tenant_id(_db):
        events.append(("platform_tenant",))
        return "platform-tenant"

    async def fake_set_tenant_context(_db, tenant_id):
        events.append(("tenant_context", tenant_id))

    monkeypatch.setattr(api, "rate_limit", fake_rate_limit)
    monkeypatch.setattr(api, "platform_tenant_id", fake_platform_tenant_id)
    monkeypatch.setattr(api, "set_tenant_context", fake_set_tenant_context)

    response = await api.track_funnel(
        api.FunnelTrackIn(event="page_view", session_id="rls-session"),
        SimpleNamespace(), FakeDb())

    assert response.status_code == 204
    assert events == [
        ("rate_limit",),
        ("platform_tenant",),
        ("tenant_context", "platform-tenant"),
        ("add", "AnalyticsEvent", "platform-tenant"),
        ("commit",),
    ]


@pytest.mark.asyncio
async def test_overview_includes_funnel_counts(client, db_session):
    pt = await _ensure_platform(db_session)
    h = await _make_admin(client, db_session)
    for name in ("product_view", "product_view", "add_to_cart",
                 "begin_checkout"):
        db_session.add(ShopFunnelEvent(
            tenant_id=pt.id, event=name, session_id="s1",
            path="/store/"))
    await db_session.commit()

    r = await client.get("/v1/platform/overview", headers=h)
    assert r.status_code == 200, r.text
    funnel = r.json()["shop"]["funnel"]
    assert funnel["product_view"] >= 2
    assert funnel["add_to_cart"] >= 1
    assert funnel["begin_checkout"] >= 1
    for name in FUNNEL_EVENTS:
        assert name in funnel


@pytest.mark.asyncio
async def test_track_persists_attribution_and_opens_session(client, db_session):
    """二期批次 A · N1：归因字段落库 + 会话首次触点建档。"""
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "product_view",
        "session_id": "sess-attr-1",
        "path": "/shop/kit-a",
        "utm_source": "newsletter",
        "utm_medium": "email",
        "utm_campaign": "spring",
        "referrer": "https://news.example.com/issue-7",
        "placement": "home_hero",
        "variant_id": "var-9",
    }, headers={"CF-IPCountry": "DE", "Accept-Language": "de-DE,de;q=0.9",
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Mobile"})
    assert r.status_code == 204, r.text

    ev = await db_session.scalar(select(ShopFunnelEvent).where(
        ShopFunnelEvent.session_id == "sess-attr-1"))
    assert (ev.utm_source, ev.utm_medium, ev.utm_campaign) == (
        "newsletter", "email", "spring")
    assert ev.placement == "home_hero" and ev.variant_id == "var-9"

    sess = await db_session.scalar(select(ShopSession).where(
        ShopSession.session_id == "sess-attr-1"))
    assert sess is not None
    assert sess.first_utm_source == "newsletter"
    assert sess.last_utm_source == "newsletter"   # 首个事件首末次同源
    assert sess.landing_path == "/shop/kit-a"
    assert sess.locale == "de-DE"


@pytest.mark.asyncio
async def test_track_trusts_edge_headers_over_client_claims(client, db_session):
    """country/device 以边缘头与 UA 为准——前端自报可以被随意伪造。"""
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "product_view",
        "session_id": "sess-spoof-1",
        "country": "US",       # 前端谎报
        "device": "desktop",   # 前端谎报
    }, headers={"CF-IPCountry": "JP",
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Mobile"})
    assert r.status_code == 204, r.text
    ev = await db_session.scalar(select(ShopFunnelEvent).where(
        ShopFunnelEvent.session_id == "sess-spoof-1"))
    assert ev.country == "JP"
    assert ev.device == "mobile"


@pytest.mark.asyncio
async def test_track_ignores_cloudflare_unknown_country(client, db_session):
    """CF 对未知来源返回 XX、对 Tor 返回 T1，都不是国家，不能当归因写进去。"""
    await _ensure_platform(db_session)
    await client.post("/v1/shop/track", json={
        "event": "product_view", "session_id": "sess-xx-1", "country": "FR",
    }, headers={"CF-IPCountry": "XX"})
    ev = await db_session.scalar(select(ShopFunnelEvent).where(
        ShopFunnelEvent.session_id == "sess-xx-1"))
    assert ev.country == "FR"  # 头无效 → 回落前端上报，而不是写入 "XX"


@pytest.mark.asyncio
async def test_session_keeps_first_touch_and_rolls_last_touch(client,
                                                              db_session):
    """首次触点写死；末次触点只被**带归因的**新事件改写。

    这是 N1 的核心语义：站内翻页不带 utm，若无条件覆盖，末次触点会被一次
    普通浏览抹成空——正好丢掉它要记的那件事。
    """
    await _ensure_platform(db_session)
    sid = "sess-touch-1"
    await client.post("/v1/shop/track", json={
        "event": "product_view", "session_id": sid, "path": "/landing",
        "utm_source": "newsletter", "utm_medium": "email",
    })
    # 站内翻页：无 utm，不得动任何触点
    await client.post("/v1/shop/track", json={
        "event": "add_to_cart", "session_id": sid, "path": "/shop/kit-a",
    })
    sess = await db_session.scalar(select(ShopSession).where(
        ShopSession.session_id == sid))
    await db_session.refresh(sess)
    assert sess.first_utm_source == "newsletter"
    assert sess.last_utm_source == "newsletter", "无 utm 的站内翻页抹掉了末次触点"

    # 从另一渠道二次进站：首次不变，末次滚动
    await client.post("/v1/shop/track", json={
        "event": "begin_checkout", "session_id": sid,
        "utm_source": "affiliate", "utm_medium": "cpc",
    })
    await db_session.refresh(sess)
    assert sess.first_utm_source == "newsletter", "首次触点被后续事件覆盖了"
    assert sess.last_utm_source == "affiliate"
    assert sess.landing_path == "/landing"      # 落地页同样只记第一次


@pytest.mark.asyncio
async def test_session_row_is_unique_per_session(client, db_session):
    """同一 session 多次上报只有一行，否则会话数会被按事件数虚增。"""
    await _ensure_platform(db_session)
    for _ in range(3):
        await client.post("/v1/shop/track", json={
            "event": "product_view", "session_id": "sess-uniq-1"})
    rows = (await db_session.scalars(select(ShopSession).where(
        ShopSession.session_id == "sess-uniq-1"))).all()
    assert len(rows) == 1


def test_shop_js_emits_funnel_track_calls():
    root = Path(__file__).resolve().parents[3]
    src = (root / "MAPstore/webfront/apps/shopfront/src/api/track.ts").read_text(
        encoding="utf-8")
    analytics = (root / "MAPstore/webfront/apps/shopfront/src/lib/analytics.ts").read_text(
        encoding="utf-8")
    assert "export function trackFunnel(" in src
    for ev in ("product_view", "add_to_cart", "begin_checkout",
               "payment_redirect"):
        assert ev in src, f"shop.js 未埋点 {ev}"
    assert "export type FunnelEvent =" in src
    assert "sendLegacyShopEvent(event" in src
    assert "export function sendLegacyShopEvent(" in analytics
    assert 'fetch("/v1/shop/track"' in analytics
    assert 'if (event === "search" || event === "search_click" || event === "return_reason") return;' in analytics
    assert 'export function consentForAnalyticsEvent(_event: string): AnalyticsConsent {' in analytics
    assert 'return "unknown";' in analytics
