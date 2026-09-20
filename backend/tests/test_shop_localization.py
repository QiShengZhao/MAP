"""_localized 多语言回落 + 语种别名归一测试。"""
from MAPstore.backend.domain import erp_models  # noqa: F401  (在 create_all 前注册 erp_* 表)
from MAPstore.services.shop_catalog.api import _localized


def test_localized_exact_and_fallback():
    d = {"en": "Tea cup", "ja": "茶碗"}
    assert _localized(d, "ja", "cup") == "茶碗"
    assert _localized(d, "ko", "cup") == "Tea cup"
    assert _localized(d, "", "cup") == "cup"
    assert _localized(None, "ja", "cup") == "cup"


def test_localized_alias_canonical():
    # 存储侧历史码 pt-BR / zh-TW，读取侧 pt / zh-Hant，均能命中
    d = {"pt-BR": "Xícara", "zh-TW": "繁體"}
    assert _localized(d, "pt", "cup") == "Xícara"
    assert _localized(d, "pt-BR", "cup") == "Xícara"
    assert _localized(d, "zh-Hant", "name") == "繁體"
    assert _localized(d, "zh-hant", "name") == "繁體"


def test_localized_case_insensitive_key():
    d = {"zh-cn": "简体"}
    assert _localized(d, "zh-CN", "name") == "简体"


def test_localized_base_lang_fallback():
    d = {"ja": "茶碗"}
    assert _localized(d, "ja-JP", "cup") == "茶碗"


async def test_categories_localized(client, db_session):
    """分类多语言：/v1/shop/categories?lang= 返回本地化名称。"""
    from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
    from MAPstore.backend.domain.catalog_models import ShopCategory
    from sqlalchemy import select

    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    c = ShopCategory(tenant_id=pt.id, slug="tea", name="茶具",
                     names={"en": "Tea Set", "ja": "茶器"})
    db_session.add(c)
    await db_session.commit()

    r = await client.get("/v1/shop/categories")
    assert r.status_code == 200
    assert r.json()["categories"][0]["name"] == "茶具"

    r = await client.get("/v1/shop/categories?lang=ja")
    assert r.json()["categories"][0]["name"] == "茶器"

    r = await client.get("/v1/shop/categories?lang=en")
    assert r.json()["categories"][0]["name"] == "Tea Set"


async def test_shop_localized(client, db_session):
    """店铺多语言：入驻带 store_names，前台 /v1/shop/shops/{slug}?lang= 本地化。"""
    from thor.domain.models import SellerShop, Tenant, User, PLATFORM_TENANT_SLUG
    from sqlalchemy import select

    reg = await client.post("/v1/auth/register", json={
        "email": "shop-i18n@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "shop-i18n"})
    tid = reg.json()["tenant_id"]
    tok = (await client.post("/v1/auth/login", json={
        "email": "shop-i18n@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "青花茶舍", "store_slug": "qinghua-tea",
        "store_names": {"en": "Qinghua Tea House", "ja": "青花茶房"},
        "description": "茶器专营", "contact_email": "a@b.com"})
    assert r.status_code == 200, r.text

    # 审核通过（平台管理员）
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    ah_cred = {"email": "shop-i18n-admin@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**ah_cred, "tenant_name": "adm"})
    u = await db_session.scalar(select(User).where(
        User.email == ah_cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    ah = {"Authorization": "Bearer " + (await client.post(
        "/v1/auth/login", json=ah_cred)).json()["access_token"]}
    r = await client.post(f"/v1/platform/shops/{tid}/approve", headers=ah, json={})
    assert r.status_code == 200, r.text

    r = await client.get("/v1/shop/shops/qinghua-tea")
    assert r.json()["shop"]["store_name"] == "青花茶舍"
    r = await client.get("/v1/shop/shops/qinghua-tea?lang=en")
    assert r.json()["shop"]["store_name"] == "Qinghua Tea House"
    r = await client.get("/v1/shop/shops/qinghua-tea?lang=ja")
    assert r.json()["shop"]["store_name"] == "青花茶房"
