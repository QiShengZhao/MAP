"""客服工单的两端入口（#45）：商城常驻提交入口 + 管理端一级工作台。

后端工单 API 早就上线了，但商城里的入口只挂在需要登录的订单页工具条上，
访客买家根本点不到；管理端的工单列表则藏在「商品管理」的一个弹窗里。
这里锁住两端入口的可达性，避免又退化成「纯后端骨架」。
"""
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120.0"}


async def _text(client, path, **kw):
    r = await client.get(path, **kw)
    assert r.status_code == 200, path
    return r.text


async def test_shopfront_exposes_support_entry_outside_orders_page(client):
    html = await _text(client, "/shopfront/", headers=BROWSER_UA)
    # 页头 + 页脚 + 首页 CTA 三处入口，都指向 #/support
    assert html.count('href="#/support"') >= 3
    assert 'id="sfSupportBtn"' in html
    assert 'id="sfFootTickets"' in html
    assert 'id="sfCallTicket"' in html
    # 入口不在订单页里，因此不能依赖登录态
    assert "function openSupport()" in html
    assert "Shop.support : Shop.guestSupport" in html


async def test_shopfront_support_route_does_not_require_login(client):
    html = await _text(client, "/shopfront/", headers=BROWSER_UA)
    body = html.split("function route()", 1)[1]
    support_branch = body.split("if (support)", 1)[1].split("if (orders)", 1)[0]
    # 订单页会先 authModal 拦截；客服分支必须直接开弹窗
    assert "authModal" not in support_branch
    assert "openSupport()" in support_branch


async def test_shop_js_support_dialogs_are_exported(client):
    js = await _text(client, "/js/shop.js")
    assert "support: supportDlg" in js
    assert "guestSupport: guestSupportDlg" in js
    # 访客走订单号 + 令牌的免登录端点
    assert "/support/guest/tickets" in js


async def test_admin_console_has_support_workbench_view(client):
    html = await _text(client, "/admin/")
    assert 'data-view="support"' in html
    assert 'id="supportContent"' in html
    assert 'href="#/support"' in html


async def test_admin_router_registers_every_nav_view(client):
    """未登记的 view 会被回退到 overview——导航链接看着在，其实点不动。"""
    import re

    html = await _text(client, "/admin/")
    nav = set(re.findall(r'data-view="([a-z]+)"', html))
    views = await _text(client, "/js/auth.js")
    registered = views.split("APP_MODE === 'admin'", 1)[1].split("}", 1)[0]
    missing = [v for v in sorted(nav) if f"{v}:" not in registered]
    assert not missing, f"导航项未在 VIEWS 登记：{missing}"


async def test_platform_js_support_view_is_paged_and_sorted(client):
    js = await _text(client, "/js/platform.js")
    assert "async function renderSupport()" in js
    assert "support: renderSupport" in js
    # 队列序必须交给后端排，前端只对当前页重排会漏掉后面的 urgent
    assert "sort: ticketSort" in js
    assert "offset: ticketOffset" in js
