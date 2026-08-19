"""网站管理模块 API 测试（/v1/erp/website/*）。

覆盖：站点配置 CRUD 与默认站点互斥、CMS 页面发布与 slug 唯一、
多语言内容手动/AI 翻译、渠道店铺全生命周期。
"""
from MAPstore.backend.domain import erp_models  # noqa: F401  确保 ERP 表注册到 metadata


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def test_website_requires_auth(client):
    assert (await client.get("/v1/erp/website/sites")).status_code == 401


async def test_website_site_crud_and_default(client):
    reg, h = await _register(client, "ws1@x.com", "ws1")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "domain": "shop.example.com",
        "default_locale": "en",
        "locales": ["en", "zh-TW", "ko", "ja", "vi", "ar"],
        "currencies": ["USD", "EUR", "JPY"], "timezone": "Asia/Hong_Kong",
        "is_default": True, "seo_title": "Industrial Parts B2B",
        "footer_text": "© 2026"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]

    # 重复 code 冲突
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "dup"})
    assert r.status_code == 409

    # 非法默认语言
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "bad", "name": "bad", "default_locale": "xx"})
    assert r.status_code == 400

    # 详情
    r = await client.get(f"/v1/erp/website/sites/{sid}", headers=h)
    d = r.json()["site"]
    assert d["default_locale"] == "en"
    assert d["is_default"] is True
    assert d["locales"] == ["en", "zh-TW", "ko", "ja", "vi", "ar"]

    # 第二个站点设为默认 → 互斥，仅一个默认
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "us", "name": "美国站", "is_default": True})
    assert r.status_code == 200
    r = await client.get("/v1/erp/website/sites", headers=h)
    defaults = [s for s in r.json()["sites"] if s["is_default"]]
    assert len(defaults) == 1 and defaults[0]["code"] == "us"

    # 更新
    r = await client.put(f"/v1/erp/website/sites/{sid}", headers=h, json={
        "name": "主站-改", "domain": "new.example.com", "status": "published",
        "default_locale": "en", "locales": ["en", "ja"],
        "currencies": ["USD"]})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/website/sites/{sid}", headers=h)
    assert r.json()["site"]["name"] == "主站-改"
    assert r.json()["site"]["status"] == "published"

    # 删除
    r = await client.delete(f"/v1/erp/website/sites/{sid}", headers=h)
    assert r.status_code == 200


async def test_website_pages_publish_and_unique(client):
    reg, h = await _register(client, "ws2@x.com", "ws2")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "default_locale": "en"})
    sid = r.json()["id"]

    r = await client.post("/v1/erp/website/pages", headers=h, json={
        "site_id": sid, "slug": "about", "title": "关于我们",
        "page_type": "about", "content": "# About\n我们的公司",
        "status": "draft"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]

    # slug 同站点唯一
    r = await client.post("/v1/erp/website/pages", headers=h, json={
        "site_id": sid, "slug": "about", "title": "重复"})
    assert r.status_code == 409

    # 非法页面类型
    r = await client.post("/v1/erp/website/pages", headers=h, json={
        "site_id": sid, "slug": "x", "title": "x", "page_type": "weird"})
    assert r.status_code == 400

    # 发布
    r = await client.post(f"/v1/erp/website/pages/{pid}/publish", headers=h,
                          json={"status": "published"})
    assert r.status_code == 200
    r = await client.get("/v1/erp/website/pages", headers=h,
                         params={"site_id": sid})
    page = r.json()["pages"][0]
    assert page["status"] == "published" and page["published_at"]

    # 更新（回草稿）
    r = await client.put(f"/v1/erp/website/pages/{pid}", headers=h, json={
        "site_id": sid, "slug": "about", "title": "关于我们v2",
        "content": "new content", "status": "draft", "page_type": "about",
        "sort_order": 1})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/website/pages", headers=h,
                         params={"site_id": sid})
    assert r.json()["pages"][0]["status"] == "draft"

    # 删除站点 → 级联删除页面
    r = await client.delete(f"/v1/erp/website/sites/{sid}", headers=h)
    assert r.status_code == 200
    r = await client.get("/v1/erp/website/pages", headers=h,
                         params={"site_id": sid})
    assert r.json()["pages"] == []


async def test_website_i18n_generate_and_manual(client):
    reg, h = await _register(client, "ws3@x.com", "ws3")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "default_locale": "en",
        "seo_title": "Industrial Parts", "footer_text": "© 2026"})
    sid = r.json()["id"]

    # AI 批量翻译：AI 关闭时 failed 计数、接口不崩；开启时生成条目
    r = await client.post("/v1/erp/website/i18n/generate", headers=h, json={
        "site_id": sid, "ref_type": "site", "ref_id": sid,
        "locales": ["ja", "ko"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["generated"] + body["failed"] + body["skipped"] >= 1
    assert body["ai_enabled"] is False  # 测试环境默认关闭

    items = (await client.get("/v1/erp/website/i18n", headers=h,
                              params={"site_id": sid})).json()["items"]
    if items:  # AI 关闭时无条目；开启时校验手动回改
        item = items[0]
        r = await client.put(f"/v1/erp/website/i18n/{item['id']}", headers=h,
                             json={"value": "手译内容", "translated": True,
                                   "auto_translated": False})
        assert r.status_code == 200
        updated = (await client.get("/v1/erp/website/i18n", headers=h,
                                    params={"site_id": sid})).json()["items"]
        assert updated[0]["translated"] is True
        assert updated[0]["auto_translated"] is False

    # 非法 ref_type
    r = await client.post("/v1/erp/website/i18n/generate", headers=h, json={
        "site_id": sid, "ref_type": "banner", "ref_id": sid,
        "locales": ["ja"]})
    assert r.status_code == 400


async def test_website_stores_lifecycle(client):
    reg, h = await _register(client, "ws4@x.com", "ws4")
    r = await client.post("/v1/erp/website/stores", headers=h, json={
        "channel": "amazon", "store_code": "US-01", "store_name": "Amazon US 01",
        "region": "US", "currency": "USD", "status": "active",
        "auth_status": "authorized", "external_shop_id": "A123"})
    assert r.status_code == 200, r.text
    store_id = r.json()["id"]

    # 同渠道同店铺码冲突
    r = await client.post("/v1/erp/website/stores", headers=h, json={
        "channel": "amazon", "store_code": "US-01", "store_name": "dup"})
    assert r.status_code == 409

    # 非法渠道
    r = await client.post("/v1/erp/website/stores", headers=h, json={
        "channel": "unknown", "store_code": "X", "store_name": "x"})
    assert r.status_code == 400

    # 列表
    r = await client.get("/v1/erp/website/stores", headers=h)
    assert len(r.json()["stores"]) == 1

    # 已授权店铺同步 → 成功并写 last_sync_at
    r = await client.post(f"/v1/erp/website/stores/{store_id}/sync", headers=h)
    assert r.status_code == 200
    assert r.json()["last_sync_at"]

    # 未授权店铺同步 → 409
    r = await client.post("/v1/erp/website/stores", headers=h, json={
        "channel": "temu", "store_code": "T-01", "store_name": "Temu",
        "auth_status": "not_authorized"})
    tid2 = r.json()["id"]
    r = await client.post(f"/v1/erp/website/stores/{tid2}/sync", headers=h)
    assert r.status_code == 409

    # 更新
    r = await client.put(f"/v1/erp/website/stores/{store_id}", headers=h, json={
        "channel": "amazon", "store_code": "US-01", "store_name": "Amazon US 01 改",
        "region": "US", "currency": "USD", "status": "paused",
        "auth_status": "authorized"})
    assert r.status_code == 200
    r = await client.get("/v1/erp/website/stores", headers=h)
    assert r.json()["stores"][0]["status"] == "paused"

    # 删除
    r = await client.delete(f"/v1/erp/website/stores/{store_id}", headers=h)
    assert r.status_code == 200


async def test_website_seo_config_and_audit(client):
    reg, h = await _register(client, "seo1@x.com", "seo1")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "domain": "shop.example.com",
        "default_locale": "en", "locales": ["en", "ja"],
        "seo_title": "", "seo_description": "", "logo_url": ""})
    sid = r.json()["id"]

    # 默认配置（无行 → 返回默认值）
    r = await client.get(f"/v1/erp/website/seo/{sid}", headers=h)
    assert r.status_code == 200
    assert r.json()["config"]["meta_robots"] == "index,follow"
    assert r.json()["config"]["primary_keywords"] == []

    # 更新 SEO 配置
    r = await client.put(f"/v1/erp/website/seo/{sid}", headers=h, json={
        "primary_keywords": ["industrial parts", "B2B parts", "CNC"],
        "meta_robots": "index,follow",
        "schema_types": ["Organization", "Product", "FAQPage"],
        "robots_rules": [{"user_agent": "*", "disallow": ["/checkout/"]}],
        "brand_name": "MAP",
        "social_links": ["https://x.com/map"]})
    assert r.status_code == 200, r.text
    r = await client.get(f"/v1/erp/website/seo/{sid}", headers=h)
    cfg = r.json()["config"]
    assert cfg["primary_keywords"] == ["industrial parts", "B2B parts", "CNC"]
    assert "Organization" in cfg["schema_types"]
    assert cfg["social_links"] == ["https://x.com/map"]

    # 非法 schema 类型被过滤（PUT 后重新 GET 校验）
    r = await client.put(f"/v1/erp/website/seo/{sid}", headers=h, json={
        "schema_types": ["Organization", "EvilType"], "primary_keywords": []})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/website/seo/{sid}", headers=h)
    assert r.json()["config"]["schema_types"] == ["Organization"]

    # 审计：站点字段缺 SEO 标题/描述/关键词/logo → 有 warn
    r = await client.get(f"/v1/erp/website/seo/{sid}/audit", headers=h)
    audit = r.json()["audit"]
    assert audit["score"] < 100
    assert any(c["item"] == "SEO 标题" and c["status"] == "warn"
               for c in audit["checks"])

    # 创建页面（无 SEO 字段）→ 进入待优化清单
    r = await client.post("/v1/erp/website/pages", headers=h, json={
        "site_id": sid, "slug": "about", "title": "关于我们",
        "page_type": "about", "content": "x", "status": "draft"})
    pid = r.json()["id"]
    r = await client.get(f"/v1/erp/website/seo/{sid}/audit", headers=h)
    pending = r.json()["audit"]["pending_pages"]
    assert any(p["id"] == pid and "title" in p["missing"] for p in pending)

    # 补齐页面 SEO 后待优化清空
    r = await client.put(f"/v1/erp/website/pages/{pid}", headers=h, json={
        "site_id": sid, "slug": "about", "title": "关于我们",
        "page_type": "about", "content": "x", "status": "draft",
        "seo_title": "About Us | MAP", "seo_description": "About our company"})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/website/seo/{sid}/audit", headers=h)
    assert r.json()["audit"]["pending_pages"] == []


async def test_website_seo_generate_fallback(client):
    reg, h = await _register(client, "seo2@x.com", "seo2")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "default_locale": "en",
        "locales": ["en", "ja", "ko"]})
    sid = r.json()["id"]
    r = await client.post("/v1/erp/website/pages", headers=h, json={
        "site_id": sid, "slug": "about", "title": "About Us",
        "page_type": "about", "content": "hello world", "status": "draft"})

    # AI 关闭（测试环境）：返回 failed 计数、不崩、不写半成品
    r = await client.post(f"/v1/erp/website/seo/{sid}/generate", headers=h,
                          json={"pages_limit": 50})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ai_enabled"] is False
    assert body["failed"] >= 1

    # 站点 SEO 字段保持为空（未写入半成品）
    r = await client.get(f"/v1/erp/website/sites/{sid}", headers=h)
    assert r.json()["site"]["seo_title"] == ""


async def test_website_seo_sitemap_robots(client):
    reg, h = await _register(client, "seo3@x.com", "seo3")
    r = await client.post("/v1/erp/website/sites", headers=h, json={
        "code": "main", "name": "主站", "domain": "shop.example.com"})
    sid = r.json()["id"]

    # sitemap 统计（平台商品为 0，CMS 页面 0）
    r = await client.get(f"/v1/erp/website/seo/{sid}/sitemap", headers=h)
    body = r.json()
    assert body["sitemap_url"].endswith("/sitemap.xml")
    assert body["stats"]["cms_pages"] == 0

    # robots 预览 + 扩展规则
    await client.put(f"/v1/erp/website/seo/{sid}", headers=h, json={
        "robots_rules": [{"user_agent": "Googlebot",
                          "disallow": ["/checkout/", "/cart/"]}]})
    r = await client.get(f"/v1/erp/website/seo/{sid}/robots", headers=h)
    content = r.json()["content"]
    assert "User-agent: Googlebot" in content
    assert "Disallow: /checkout/" in content
    assert content.startswith("# robots.txt preview for shop.example.com")
