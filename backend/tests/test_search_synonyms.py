"""批次 C · C1-4：租户同义词表 + 查询展开。"""
from sqlalchemy import inspect, select, text

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ShopSearchSynonym
from MAPstore.services.shop_catalog.search import apply_search, expand_query
from MAPstore.services.shop_catalog.synonyms import (
    delete_synonym, list_synonyms, upsert_synonym,
)


async def _platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


async def _register(client, email: str, tenant: str):
    await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant,
    })
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd",
    })).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# ---------- 同步展开钩子 ----------
def test_expand_query_unknown_or_empty_is_identity():
    assert expand_query("  Tea Kit  ") == ["Tea Kit"]
    assert expand_query("") == []
    assert expand_query("   ") == []
    assert expand_query("无线") == ["无线"]
    assert expand_query("Tea Kit", []) == ["Tea Kit"]
    assert expand_query("充电", [("charger", ["adapter"])]) == ["充电"]


def test_expand_query_matches_term_or_alias_case_insensitive():
    rows = [("charger", ["充电", "wireless charger"])]
    hit_alias = expand_query("  充电  ", rows)
    assert hit_alias[0] == "充电"
    assert "charger" in hit_alias
    assert "wireless charger" in hit_alias

    hit_term = expand_query("CHARGER", rows)
    assert hit_term[0] == "CHARGER"
    assert "充电" in hit_term
    assert "wireless charger" in hit_term
    assert len([t for t in hit_term if t.lower() == "charger"]) == 1


def test_expand_query_unions_matching_groups_and_dedupes():
    rows = [
        ("mug", ["杯子", "cup"]),
        ("cup", ["杯子", "mug"]),
    ]
    out = expand_query("杯子", rows)
    assert out[0] == "杯子"
    lowered = [t.lower() for t in out]
    assert lowered.count("杯子") == 1
    assert "mug" in lowered
    assert "cup" in lowered


# ---------- 服务层 ----------
async def test_upsert_and_list_are_tenant_scoped(db_session):
    pt = await _platform(db_session)
    other = Tenant(name="他店", slug="other-syn")
    db_session.add(other)
    await db_session.commit()

    row = await upsert_synonym(
        db_session, tenant_id=pt.id, term="  Charger  ",
        aliases=[" 充电 ", "", "adapter"])
    await db_session.commit()
    assert row.term == "Charger"
    assert row.aliases == ["充电", "adapter"]

    again = await upsert_synonym(
        db_session, tenant_id=pt.id, term="charger",
        aliases=["充电头"])
    await db_session.commit()
    assert again.id == row.id
    assert again.aliases == ["充电头"]

    await upsert_synonym(
        db_session, tenant_id=other.id, term="charger",
        aliases=["别人的"])
    await db_session.commit()

    mine = await list_synonyms(db_session, tenant_id=pt.id)
    assert [r.term for r in mine] == ["Charger"]
    assert mine[0].aliases == ["充电头"]


async def test_delete_synonym_is_tenant_scoped(db_session):
    pt = await _platform(db_session)
    other = Tenant(name="他店2", slug="other-syn-2")
    db_session.add(other)
    await db_session.commit()
    row = await upsert_synonym(
        db_session, tenant_id=pt.id, term="mug", aliases=["杯子"])
    await db_session.commit()

    assert await delete_synonym(
        db_session, tenant_id=other.id, synonym_id=row.id) is False
    assert await delete_synonym(
        db_session, tenant_id=pt.id, synonym_id=row.id) is True
    await db_session.commit()
    assert await list_synonyms(db_session, tenant_id=pt.id) == []


# ---------- apply_search 必须读库 ----------
async def test_apply_search_expands_from_tenant_db(db_session):
    pt = await _platform(db_session)
    product = Product(
        tenant_id=pt.id, name="Wireless Charger",
        description="Fast pad", price_cents=1999, stock=4,
        payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    await upsert_synonym(
        db_session, tenant_id=pt.id, term="charger",
        aliases=["充电头"])
    await db_session.commit()

    stmt = select(Product).where(Product.tenant_id == pt.id,
                                 Product.active.is_(True))
    miss = await apply_search(db_session, stmt, "充电头")
    assert miss.total == 0

    hit = await apply_search(db_session, stmt, "充电头", tenant_id=pt.id)
    assert hit.total == 1
    rows = (await db_session.scalars(hit.stmt)).all()
    assert rows[0].id == product.id


async def test_apply_search_does_not_use_other_tenant_synonyms(db_session):
    pt = await _platform(db_session)
    other = Tenant(name="隔离店", slug="iso-syn")
    db_session.add(other)
    await db_session.commit()
    db_session.add(Product(
        tenant_id=pt.id, name="Tea Kit", description="Gift set",
        price_cents=1500, stock=2, payment_provider="stripe"))
    await db_session.commit()
    await upsert_synonym(
        db_session, tenant_id=other.id, term="tea",
        aliases=["茶壶套装"])
    await db_session.commit()

    stmt = select(Product).where(Product.tenant_id == pt.id,
                                 Product.active.is_(True))
    out = await apply_search(db_session, stmt, "茶壶套装", tenant_id=pt.id)
    assert out.total == 0


async def test_shop_list_uses_seeded_synonym(client, db_session):
    pt = await _platform(db_session)
    product = Product(
        tenant_id=pt.id, name="Coffee Mug",
        description="Ceramic cup", price_cents=2500, stock=8,
        payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    await upsert_synonym(
        db_session, tenant_id=pt.id, term="mug",
        aliases=["马克杯"])
    await db_session.commit()

    r = await client.get("/v1/shop/products", params={"q": "马克杯"})
    assert r.status_code == 200, r.text
    ids = [p["id"] for p in r.json()["products"]]
    assert product.id in ids
    assert r.json()["total"] >= 1


# ---------- ERP 薄封装 ----------
async def test_erp_synonym_http_create_list_delete(client):
    headers = await _register(client, "syn-admin@example.com", "syn-admin")
    created = await client.post("/v1/erp/shop/search-synonyms", headers=headers,
                                json={"term": "charger",
                                      "aliases": ["充电", "adapter"]})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["term"] == "charger"
    assert body["aliases"] == ["充电", "adapter"]

    listed = await client.get("/v1/erp/shop/search-synonyms", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["synonyms"][0]["id"] == body["id"]

    deleted = await client.delete(
        f"/v1/erp/shop/search-synonyms/{body['id']}", headers=headers)
    assert deleted.status_code == 200
    empty = await client.get("/v1/erp/shop/search-synonyms", headers=headers)
    assert empty.json()["synonyms"] == []


async def test_erp_synonym_http_is_tenant_isolated(client):
    headers_a = await _register(client, "syn-a@example.com", "syn-a")
    headers_b = await _register(client, "syn-b@example.com", "syn-b")
    created = await client.post("/v1/erp/shop/search-synonyms",
                                headers=headers_b,
                                json={"term": "private", "aliases": ["密词"]})
    assert created.status_code == 200
    sid = created.json()["id"]

    listed = await client.get("/v1/erp/shop/search-synonyms", headers=headers_a)
    assert listed.json()["synonyms"] == []
    assert (await client.delete(
        f"/v1/erp/shop/search-synonyms/{sid}",
        headers=headers_a)).status_code == 404


# ---------- 迁移 ----------
def test_migration_0095_revision_and_has_table_guard(tmp_path):
    from importlib.machinery import SourceFileLoader
    from pathlib import Path

    from sqlalchemy import create_engine

    path = (Path(__file__).resolve().parents[1]
            / "alembic" / "versions" / "20260815_0095_search_synonyms.py")
    mod = SourceFileLoader("rev_0095", str(path)).load_module()
    assert mod.revision == "0095"
    assert mod.down_revision == "0094"

    engine = create_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE shop_search_synonyms ("
            "id TEXT PRIMARY KEY, tenant_id TEXT, term TEXT, aliases TEXT)"))
        mod.apply_upgrade(conn)
        tables = inspect(conn).get_table_names()
    engine.dispose()
    assert tables.count("shop_search_synonyms") == 1


def test_shop_search_synonym_model_is_catalog_bound():
    from thor_platform.db_bindings import CATALOG, db_of
    assert ShopSearchSynonym.__tablename__ == "shop_search_synonyms"
    assert db_of(ShopSearchSynonym) == CATALOG
    assert db_of("shop_search_synonyms") == CATALOG
