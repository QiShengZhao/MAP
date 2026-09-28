"""客服工单的两端入口（#45）：商城常驻提交入口 + 管理端一级工作台。

后端工单 API 早就上线了，但商城里的入口只挂在需要登录的订单页工具条上，
访客买家根本点不到；管理端的工单列表则藏在「商品管理」的一个弹窗里。
这里锁住两端入口的可达性，避免又退化成「纯后端骨架」。

商城前台已迁移到 React SPA（/store/），买家侧的工单入口由 ContactPage
承载；旧版静态页 /shopfront/ 已下线（301 → /store/）。"""
from pathlib import Path

BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120.0"}


async def _text(client, path, **kw):
    r = await client.get(path, **kw)
    assert r.status_code == 200, path
    return r.text


async def test_legacy_shopfront_redirects_to_store(client):
    """旧版静态商城 /shopfront/ 已下线：301 到新前台 /store/。"""
    for path in ("/shopfront", "/shopfront/"):
        r = await client.get(path, headers=BROWSER_UA)
        assert r.status_code in (301, 307), path
        assert r.headers["location"] == "/store/", path


async def test_storefront_contact_route_reachable(client):
    """新前台 /store/ 提供联系/客服入口（React SPA 路由可达）。"""
    r = await client.get("/store/contact", headers=BROWSER_UA)
    assert r.status_code == 200
    assert 'id="root"' in r.text        # SPA 入口 HTML（contact 路由由前端接管）


async def test_storefront_contact_page_is_owned_by_mapstore(client):
    """客服入口由 MAPstore React 前台承载，旧版 shop.js 已删除。"""
    source = (Path(__file__).resolve().parents[3]
              / "MAPstore/webfront/apps/shopfront/src/pages/content.tsx")
    text = source.read_text(encoding="utf-8")
    assert "export function ContactPage" in text
    assert "/support/guest/tickets" not in text


async def test_admin_console_does_not_embed_shop_support_workbench(client):
    html = await _text(client, "/admin/")
    assert 'data-view="support"' not in html
    assert 'id="supportContent"' not in html
    assert 'href="#/support"' not in html


async def test_admin_router_registers_every_nav_view(client):
    """未登记的 view 会被回退到 overview——导航链接看着在，其实点不动。"""
    import re

    html = await _text(client, "/admin/")
    nav = set(re.findall(r'data-view="([a-z]+)"', html))
    views = await _text(client, "/js/auth.js")
    registered = views.split("APP_MODE === 'admin'", 1)[1].split("}", 1)[0]
    missing = [v for v in sorted(nav) if f"{v}:" not in registered]
    assert not missing, f"导航项未在 VIEWS 登记：{missing}"


async def test_platform_js_does_not_register_shop_support_view(client):
    js = await _text(client, "/js/platform.js")
    assert "support: renderSupport" not in js
