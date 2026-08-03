"""双端架构入口测试：桌面端（/desktop/）与管理端（/admin/）目录拆分、运行时配置注入。"""


async def test_root_redirects_to_desktop(client):
    r = await client.get("/")
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/desktop/"


async def test_desktop_entry_served(client):
    r = await client.get("/desktop/")
    assert r.status_code == 200
    body = r.text
    assert 'data-app="desktop"' in body
    # 桌面端承载聊天 + 工作台（工件/记忆/沙箱/用量），不应包含管理类视图与脚本
    assert "view-workbench" in body
    assert "workbench.js" in body
    assert "view-ops" not in body
    assert "view-risk" not in body
    assert "view-config" not in body
    assert "ops.js" not in body
    assert "risk.js" not in body
    assert "chat.js" in body
    # 运行时配置须在 api.js 之前注入
    assert "client-config.js" in body
    assert body.index("client-config.js") < body.index("js/api.js")


async def test_admin_entry_served(client):
    r = await client.get("/admin/")
    assert r.status_code == 200
    body = r.text
    assert 'data-app="admin"' in body
    # 管理端承载运维/风控/配置，不应包含聊天视图与脚本
    assert "view-ops" in body
    assert "view-risk" in body
    assert "view-config" in body
    assert "ops.js" in body
    assert "risk.js" in body
    assert "chat.js" not in body
    assert "workbench.js" not in body
    assert "client-config.js" in body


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
