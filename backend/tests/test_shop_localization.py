"""_localized 多语言回落 + 语种别名归一测试。"""
from services.shop_catalog.api import _localized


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
    from app.domain.models import ShopCategory, Tenant, PLATFORM_TENANT_SLUG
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
