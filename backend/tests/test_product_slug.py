"""C2：商品 slug —— 唯一、id/slug 都能打开、旧 id URL 301、sitemap 用 slug。"""
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant, User
from MAPstore.backend.domain.catalog_models import Product, ShopCategory

pytestmark = pytest.mark.asyncio


async def _make_admin(client, db_session, email="slug-boss@x.com"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "slug-boss"})
    u = await db_session.scalar(select(User).where(User.email == email))
    u.is_platform_admin = True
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
        await db_session.flush()
    cat = await db_session.scalar(select(ShopCategory).where(
        ShopCategory.tenant_id == pt.id, ShopCategory.slug == "slug-cat"))
    if not cat:
        cat = ShopCategory(tenant_id=pt.id, slug="slug-cat", name="Slug Cat")
        db_session.add(cat)
        await db_session.commit()
    else:
        await db_session.commit()
    return pt, cat


async def _create(client, headers, name, **extra):
    body = {"name": name, "price_cents": 1999, "stock": 5,
            "category_id": extra.pop("category_id", "c1"),
            "active": True, **extra}
    r = await client.post("/v1/platform/products", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def test_tenant_slug_unique_constraint(db_session):
    """同一租户不能有两条相同 slug；冲突必须在约束层拦住。"""
    pt, _ = await _ensure_platform(db_session)
    db_session.add(Product(tenant_id=pt.id, name="Mug A", slug="same-mug",
                           price_cents=100, stock=1, category_id="c1"))
    db_session.add(Product(tenant_id=pt.id, name="Mug B", slug="same-mug",
                           price_cents=100, stock=1, category_id="c1"))
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_same_name_products_get_distinct_slug_suffix(client, db_session):
    """同名创建：第二条拿到短后缀，两条都能打开且 slug 不同。"""
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    a = await _create(client, h, "Wireless Mug")
    b = await _create(client, h, "Wireless Mug")
    assert a["slug"]
    assert b["slug"]
    assert a["slug"] != b["slug"]
    assert a["slug"] == "wireless-mug" or a["slug"].startswith("wireless-mug-")
    assert b["slug"].startswith("wireless-mug")
    assert "-" in b["slug"] or a["slug"] != "wireless-mug"


async def test_detail_opens_by_id_and_by_slug(client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    p = await _create(client, h, "Heritage Teapot")
    by_id = await client.get(f"/v1/shop/products/{p['id']}")
    by_slug = await client.get(f"/v1/shop/products/{p['slug']}")
    assert by_id.status_code == 200 and by_slug.status_code == 200
    assert by_id.json()["id"] == by_slug.json()["id"] == p["id"]
    assert by_id.json()["slug"] == by_slug.json()["slug"] == p["slug"]


async def test_old_product_id_url_301s_to_slug(client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    p = await _create(client, h, "Lotus Scroll Vase")
    assert p["slug"] != p["id"]
    r = await client.get(f"/product/{p['id']}", follow_redirects=False)
    assert r.status_code == 301, r.text
    loc = r.headers.get("location") or ""
    assert loc.endswith(f"/product/{p['slug']}") or loc == f"/product/{p['slug']}"
    dest = await client.get(f"/product/{p['slug']}", follow_redirects=False)
    assert dest.status_code == 200
    assert f"/product/{p['slug']}" in dest.text
    assert '"@type": "Product"' in dest.text or '"@type":"Product"' in dest.text


async def test_sitemap_and_llms_for_new_product_have_no_bare_id(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    p = await _create(client, h, "Cobalt Planter")
    sm = await client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert f"/product/{p['slug']}" in sm.text
    assert f"/product/{p['id']}" not in sm.text
    llms = await client.get("/llms.txt")
    assert llms.status_code == 200
    assert f"/product/{p['slug']}" in llms.text
    assert f"/product/{p['id']}" not in llms.text


async def test_renaming_does_not_change_slug_unless_explicit(client, db_session):
    """slug 默认不可变：改名不改 slug；显式改 slug 后旧 id 仍 301 到新 slug。"""
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    p = await _create(client, h, "Scholar Brush Pot")
    old = p["slug"]
    r = await client.put(f"/v1/platform/products/{p['id']}", headers=h,
                         json={"name": "New Brush Pot Name"})
    assert r.status_code == 200, r.text
    assert r.json()["slug"] == old
    r = await client.put(f"/v1/platform/products/{p['id']}", headers=h,
                         json={"slug": "explicit-brush-pot"})
    assert r.status_code == 200, r.text
    assert r.json()["slug"] == "explicit-brush-pot"
    redir = await client.get(f"/product/{p['id']}", follow_redirects=False)
    assert redir.status_code == 301
    loc = redir.headers.get("location") or ""
    assert loc.endswith("/product/explicit-brush-pot")
