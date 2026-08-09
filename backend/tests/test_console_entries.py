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


async def test_site_language_negotiation(client):
    """官网语言协商：?lang= 优先，其次 Accept-Language，兜底 en；ar 输出 RTL。"""
    # ?lang=zh 显式指定
    r = await client.get("/site/?lang=zh")
    assert r.status_code == 200
    assert 'lang="zh"' in r.text
    assert "产品矩阵" in r.text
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
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/shopfront/"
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
    assert 'data-app="desktop"' in body
    # 桌面端承载聊天 + 工作台（工件/记忆/沙箱/用量），不应包含管理类视图与脚本
    assert "view-workbench" in body
    assert _has(body, "workbench")
    assert "view-ops" not in body
    assert "view-risk" not in body
    assert "view-config" not in body
    assert not _has(body, "ops")
    assert not _has(body, "risk")
    assert _has(body, "chat")
    # 运行时配置须在 api.js 之前注入（容忍指纹哈希）
    assert _has(body, "client-config")
    assert _pos(body, "client-config") < _pos(body, "api")


async def test_admin_entry_served(client):
    r = await client.get("/admin/")
    assert r.status_code == 200
    body = r.text
    assert 'data-app="admin"' in body
    # 管理端是平台管理员专属控制台（总览/租户/用户/运行/风控）
    assert "view-overview" in body
    assert "view-tenants" in body
    assert "view-users" in body
    assert _has(body, "platform")
    assert "仅平台管理员可访问" in body
    # 不应包含聊天/工作台视图与脚本
    assert not _has(body, "chat")
    assert not _has(body, "workbench")
    assert _has(body, "client-config")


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
    from app.config import settings
    monkeypatch.setattr(settings, "PUBLIC_API_BASE", "https://api.example.com/")
    r = await client.get("/client-config.js")
    assert 'window.API_BASE = "https://api.example.com";' in r.text  # 尾部 / 被规范化


async def test_client_config_rejects_invalid_base(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "PUBLIC_API_BASE", 'javascript:alert(1)";')
    r = await client.get("/client-config.js")
    assert 'window.API_BASE = "";' in r.text  # 非法值降级为同源
