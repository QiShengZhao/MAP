"""三端架构入口测试：官网（/site/）、客户端壳页面（/desktop/）与管理端（/admin/）
目录拆分、运行时配置注入。

静态 js/css 在构建期内容指纹化（auth.js → auth.<hash>.js），故脚本引用断言
用 _has/_pos 容忍可选哈希段，而非精确匹配文件名。"""
import re

import pytest


def _script(name: str) -> re.Pattern:
    """匹配 name.js 或指纹化的 name.<hash>.js / name.<hash>.css。"""
    return re.compile(r"(?:^|/)" + re.escape(name)
                      + r"(?:\.[0-9a-f]{6,})?\.(?:js|css)")


def _has(body: str, name: str) -> bool:
    return _script(name).search(body) is not None


def _pos(body: str, name: str) -> int:
    m = _script(name).search(body)
    return m.start() if m else -1


async def test_root_redirects_to_site(client):
    r = await client.get("/")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/site/"


async def test_platform_readiness_checks_bound_dependencies(client):
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


async def test_site_entry_served(client):
    r = await client.get("/site/")
    assert r.status_code == 200
    body = r.text
    # 官网是纯展示页：产品介绍 + 客户端下载（链接从同源 /latest-release
    # 服务端代理获取），不含管理后台入口与应用脚本
    # 官网面向海外用户：默认语言为英文
    assert "Product lineup" in body
    assert "/latest-release" in body
    assert "/admin" not in body
    assert not _has(body, "api")
    # 商城免登录浏览视图在官网内联渲染（不加载应用脚本）
    assert "shopView" in body
    # 多语言 SEO：输出 hreflang alternate（含 x-default）
    assert 'hreflang="en"' in body and 'hreflang="x-default"' in body
    # 官网输出单一 canonical、社交分享元信息和产品结构化数据；产品图标为同源 SVG。
    assert 'rel="canonical"' in body and 'property="og:title"' in body
    assert '"@type": "SoftwareApplication"' in body
    assert '/site/icons/agent.svg' in body
    assert "{{" not in body
    icon = await client.get("/site/icons/agent.svg")
    assert icon.status_code == 200
    assert "image/svg+xml" in icon.headers.get("content-type", "")


async def test_site_language_negotiation(client):
    """官网语言协商：?lang= 优先，其次 Accept-Language，兜底 en；ar 输出 RTL。"""
    # ?lang=zh 显式指定
    r = await client.get("/site/?lang=zh")
    assert r.status_code == 200
    assert 'lang="zh"' in r.text
    assert "产品矩阵" in r.text
    assert "{{" not in r.text
    # Accept-Language 首段匹配（zh-CN → zh）
    r = await client.get("/site/", headers={"accept-language": "zh-CN,zh;q=0.9"})
    assert 'lang="zh"' in r.text
    # ar：RTL 排版
    r = await client.get("/site/?lang=ar")
    assert r.status_code == 200
    assert 'lang="ar"' in r.text and 'dir="rtl"' in r.text
    assert "منصة واحدة" in r.text
    # 未收录语种回退英文
    r = await client.get("/site/?lang=xx")
    assert r.status_code == 200
    assert 'lang="en"' in r.text
    assert "Product lineup" in r.text


async def test_shop_orders_aliases_redirect(client):
    r = await client.get("/shop")
    assert r.status_code in (301, 302, 307)
    assert r.headers["location"] == "/store/"
    # 旧版静态商城入口（已下线）→ 新前台
    for path in ("/shopfront", "/shopfront/"):
        r = await client.get(path)
        assert r.status_code in (301, 302, 307), path
        assert r.headers["location"] == "/store/", path
    r = await client.get("/orders")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/desktop/#/orders"


async def test_latest_release_proxy_shape(client):
    # 无论 GitHub API 可达与否，均返回含 tag/assets 的 JSON（失败时空 assets 回退）
    r = await client.get("/latest-release")
    assert r.status_code == 200
    d = r.json()
    assert set(d.keys()) == {"tag", "assets"}
    assert isinstance(d["assets"], list)


async def test_desktop_entry_served(client):
    r = await client.get("/desktop/")
    assert r.status_code == 200
    body = r.text
    # 桌面端为 React SPA（client 构建产物，青花瓷工作台），入口 HTML 挂载到 #root
    assert 'id="root"' in body
    assert "/desktop/assets/" in body
    # API 走同源 /v1（API_BASE 编译期注入，非运行时 client-config.js）


async def test_desktop_spa_deep_link_and_asset(client):
    entry = await client.get("/desktop/")
    assert entry.status_code == 200
    deep_link = await client.get("/desktop/login")
    assert deep_link.status_code == 200
    assert deep_link.text == entry.text
    head = await client.head("/desktop/login")
    assert head.status_code == 200
    match = re.search(r'(/desktop/assets/index-[^"\']+\.js)', entry.text)
    assert match, "desktop entry bundle not found"
    asset = await client.get(match.group(1))
    assert asset.status_code == 200


async def test_admin_entry_served(client):
    r = await client.get("/admin/")
    assert r.status_code == 200
    body = r.text
    # 管理端为 React SPA（console 构建产物），入口 HTML 挂载到 #root
    assert 'id="root"' in body
    assert "/admin/assets/" in body
    assert "管理后台" in body


async def test_admin_spa_deep_link(client):
    # SPA 深链回退入口 HTML（React 路由接管）
    r = await client.get("/admin/runs")
    assert r.status_code == 200
    assert 'id="root"' in r.text
    # 静态资源按当前构建指纹返回（不可写死 Vite hash）。
    entry = await client.get("/admin/")
    match = re.search(r'(/admin/assets/index-[^"\']+\.js)', entry.text)
    assert match, "admin entry bundle not found"
    r = await client.get(match.group(1))
    assert r.status_code == 200


async def test_subdomain_host_rewrite(client):
    # admin 子域根路径 → 307 到 /admin/（浏览器 URL 与 SPA basename 对齐）
    r = await client.get("/", headers={"host": "admin.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/admin/"
    # admin 子域 SPA 深链 → 307 到 /admin/runs
    r = await client.get("/runs", headers={"host": "admin.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/admin/runs"
    # 已带 basename 的路径不再重定向（SPA 内导航刷新的深链）
    r = await client.get("/admin/runs", headers={"host": "admin.metaflowing.com"})
    assert r.status_code == 200
    assert 'id="root"' in r.text
    # API 与共享静态资源不被改写
    r = await client.get("/healthz", headers={"host": "admin.metaflowing.com"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    r = await client.head("/", headers={"host": "admin.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/admin/"


async def test_production_apex_redirects_to_canonical_www_for_get_and_head(
        client, monkeypatch):
    """The apex must never serve a second origin (including HEAD probes)."""
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "ENV", "production")
    for method in ("GET", "HEAD"):
        r = await client.request(
            method, "/store/?utm_source=launch&utm_source=launch2",
            headers={"host": "metaflowing.com"})
        assert r.status_code == 308
        assert r.headers["location"] == (
            "https://www.metaflowing.com/store/"
            "?utm_source=launch&utm_source=launch2")
        assert "metaflowing.com.evil.example" not in r.headers["location"]

    # The canonical host remains directly serviceable and is not redirected
    # back to itself.  HEAD must be accepted by the same static entry.
    for method in ("GET", "HEAD"):
        r = await client.request(method, "/store/",
                                 headers={"host": "www.metaflowing.com"})
        assert r.status_code == 200


async def test_production_apex_preserves_admin_and_erp_paths(client, monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "ENV", "production")
    for path in ("/admin/", "/erp/"):
        r = await client.get(path, headers={"host": "metaflowing.com"})
        assert r.status_code == 308
        assert r.headers["location"] == f"https://www.metaflowing.com{path}"

    # Admin/ERP entry points work on the canonical host for both browser
    # navigations and load-balancer HEAD health probes.
    for path in ("/admin/", "/erp/"):
        for method in ("GET", "HEAD"):
            r = await client.request(method, path,
                                     headers={"host": "www.metaflowing.com"})
            assert r.status_code == 200, (method, path)


async def test_erp_host_rewrite(client):
    # erp 子域根路径 → 307 到 /erp/
    r = await client.get("/", headers={"host": "erp.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/erp/"
    # erp 子域 SPA 深链 → 307 到 /erp/purchase
    r = await client.get("/purchase", headers={"host": "erp.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/erp/purchase"
    # 已带 basename 的深链与静态资源不重定向
    r = await client.get("/erp/purchase", headers={"host": "erp.metaflowing.com"})
    assert r.status_code == 200
    assert 'id="root"' in r.text
    r = await client.get("/erp/assets/index-CDxmmxJk.js",
                         headers={"host": "erp.metaflowing.com"})
    assert r.status_code == 200
    r = await client.head("/", headers={"host": "erp.metaflowing.com"})
    assert r.status_code == 307
    assert r.headers["location"] == "/erp/"


async def test_store_entry_served(client):
    """React 商城前台（/store/）：新前台 SPA 托管。"""
    r = await client.get("/store/")
    assert r.status_code == 200
    body = r.text
    assert 'id="root"' in body
    # 资源路径必须带 /store/ 前缀（vite base），否则子路径部署下 404
    assert "/store/assets/" in body


async def test_store_spa_deep_link(client):
    # BrowserRouter basename=/store：深链回退入口 HTML 交给前端路由
    for path in ("/store/shop", "/store/product/p-1", "/store/policy/terms"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert 'id="root"' in r.text, path
    # 真实存在的静态资源按文件返回，不被回退吞掉
    r = await client.get("/store/favicon.svg")
    assert r.status_code == 200
    assert "svg" in r.headers["content-type"]


async def test_store_path_redirects(client):
    r = await client.get("/store")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/store/"


async def test_store_deep_link_falls_back_to_spa(client):
    """新前台 SPA 深链：/store/ 由 Catalog SEO 注入；深链回退入口 HTML。"""
    r = await client.get("/store/")
    assert r.status_code == 200
    assert 'id="root"' in r.text
    assert "application/ld+json" in r.text    # Catalog SEO 的 JSON-LD 注入仍生效
    r = await client.get("/store/shop")
    assert r.status_code == 200
    assert 'id="root"' in r.text


async def test_admin_path_redirects(client):
    r = await client.get("/admin")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/admin/"


async def test_desktop_path_redirects(client):
    r = await client.get("/desktop")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/desktop/"


async def test_legacy_admin_html_redirects(client):
    # 拆分前的旧地址保持可达
    r = await client.get("/admin.html")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/admin/"


async def test_static_entries_disable_heuristic_cache(client):
    # HTML 入口与 JS/CSS 必须 no-cache：浏览器每次访问都再验证，
    # 避免缓存旧版脚本导致功能异常（旧 HTML 会引用旧版 ?v= 脚本）
    for path in ("/admin/", "/desktop/", "/site/",
                 "/js/auth.js?v=20260804-fix", "/css/console.css?v=20260804-platform"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert "no-cache" in r.headers.get("cache-control", ""), path


async def test_client_config_default_same_origin(client):
    r = await client.get("/client-config.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/javascript")
    assert 'window.API_BASE = "";' in r.text


async def test_client_config_honors_public_api_base(client, monkeypatch):
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "PUBLIC_API_BASE", "https://api.example.com/")
    r = await client.get("/client-config.js")
    assert 'window.API_BASE = "https://api.example.com";' in r.text  # 尾部 / 被规范化


async def test_client_config_rejects_invalid_base(client, monkeypatch):
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "PUBLIC_API_BASE", 'javascript:alert(1)";')
    r = await client.get("/client-config.js")
    assert 'window.API_BASE = "";' in r.text  # 非法值降级为同源
