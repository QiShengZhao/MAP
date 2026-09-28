"""C1 站内搜索：CJK/ASCII、零结果兜底、分面计数、SQLite LIKE 回落。

索引存在性断言在 SQLite 上跳过（C1-6）；PG 的 tsvector/trgm 由迁移
0094 在 postgresql 方言下创建，单测库走 LIKE。
"""
import pytest
from sqlalchemy import inspect, select, text

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ShopCategory


async def _platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


async def _seed_catalog(db_session):
    """两分类、四件货：覆盖 CJK/ASCII、价格桶、标签、近拼写兜底。"""
    pt = await _platform(db_session)
    chargers = ShopCategory(tenant_id=pt.id, slug="chargers", name="Chargers")
    drink = ShopCategory(tenant_id=pt.id, slug="drinkware", name="Drinkware")
    db_session.add_all([chargers, drink])
    await db_session.flush()
    charger = Product(
        tenant_id=pt.id,
        name="无线充电器 Wireless Charger",
        description="Fast charging pad 快充",
        price_cents=1999,
        stock=10,
        payment_provider="stripe",
        category_id=chargers.id,
        tags=["electronics", "new"],
    )
    mug = Product(
        tenant_id=pt.id,
        name="Coffee Mug",
        description="Ceramic cup",
        price_cents=2500,
        stock=8,
        payment_provider="stripe",
        category_id=drink.id,
        tags=["drinkware"],
    )
    vase = Product(
        tenant_id=pt.id,
        name="Blue Vase",
        description="Porcelain gift",
        price_cents=8000,
        stock=3,
        payment_provider="stripe",
        category_id=drink.id,
        tags=["home"],
    )
    kit = Product(
        tenant_id=pt.id,
        name="Tea Kit",
        description="Gift set",
        price_cents=15000,
        stock=2,
        payment_provider="stripe",
        category_id=drink.id,
        tags=["kits", "new"],
    )
    db_session.add_all([charger, mug, vase, kit])
    await db_session.commit()
    return pt, {"chargers": chargers, "drink": drink}, {
        "charger": charger, "mug": mug, "vase": vase, "kit": kit,
    }


def _ids(body):
    return [p["id"] for p in body["products"]]


def _names(body):
    return [p["name"] for p in body["products"]]


# ---------- C1-4 钩子：空/未知词仍恒等；有同义词则展开 ----------
def test_expand_query_is_identity_hook():
    from MAPstore.services.shop_catalog.search import expand_query
    assert expand_query("  Tea Kit  ") == ["Tea Kit"]
    assert expand_query("") == []
    assert expand_query("   ") == []
    assert expand_query("无线") == ["无线"]
    assert expand_query("无线", []) == ["无线"]
    out = expand_query("充电", [("charger", ["充电", "wireless charger"])])
    assert out[0] == "充电"
    assert "charger" in out
    assert "wireless charger" in out


# ---------- C1-6：CJK + ASCII ----------
async def test_cjk_and_ascii_query_hits(client, db_session):
    _, _, products = await _seed_catalog(db_session)
    charger_id = products["charger"].id

    r = await client.get("/v1/shop/products", params={"q": "无线"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert charger_id in _ids(body)
    assert body["total"] >= 1
    assert body.get("fallback") is not True

    r = await client.get("/v1/shop/products", params={"q": "Wireless"})
    body = r.json()
    assert charger_id in _ids(body)
    assert body["total"] >= 1


async def test_ascii_query_hits_description_and_tags(client, db_session):
    _, _, products = await _seed_catalog(db_session)

    r = await client.get("/v1/shop/products", params={"q": "Porcelain"})
    assert products["vase"].id in _ids(r.json())

    r = await client.get("/v1/shop/products", params={"q": "electronics"})
    assert products["charger"].id in _ids(r.json())


# ---------- C1-5：零结果兜底，primary total 仍为 0 ----------
async def test_zero_result_keeps_total_zero_and_offers_suggestions(
        client, db_session):
    _, _, products = await _seed_catalog(db_session)
    r = await client.get("/v1/shop/products", params={"q": "wirless"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 0
    assert body["products"] == []
    assert body["fallback"] is True
    sug_ids = [p["id"] for p in body["suggestions"]]
    assert products["charger"].id in sug_ids
    assert body.get("did_you_mean")
    assert "无线" in body["did_you_mean"] or "Charger" in body["did_you_mean"]


async def test_garbage_query_is_zero_hit_not_a_match(client, db_session):
    await _seed_catalog(db_session)
    r = await client.get("/v1/shop/products", params={"q": "xyzzyqwerty"})
    body = r.json()
    assert body["total"] == 0
    assert body["products"] == []
    assert body["fallback"] is True


# ---------- C1-3：分面是当前过滤结果上的计数 ----------
async def test_facets_on_unfiltered_list(client, db_session):
    _, cats, _ = await _seed_catalog(db_session)
    r = await client.get("/v1/shop/products")
    body = r.json()
    facets = body["facets"]
    cat_counts = {c["id"]: c["count"] for c in facets["categories"]}
    assert cat_counts[cats["chargers"].id] == 1
    assert cat_counts[cats["drink"].id] == 3

    buckets = {b["key"]: b["count"] for b in facets["price_buckets"]}
    assert buckets["0-1999"] == 1
    assert buckets["2000-4999"] == 1
    assert buckets["5000-9999"] == 1
    assert buckets["10000+"] == 1

    tags = {t["tag"]: t["count"] for t in facets["tags"]}
    assert tags["new"] == 2
    assert tags["kits"] == 1
    assert tags["electronics"] == 1


async def test_facet_counts_are_post_filter(client, db_session):
    """选了类目之后，价格桶/标签只统计该类目下的商品。"""
    _, cats, _ = await _seed_catalog(db_session)
    r = await client.get("/v1/shop/products",
                         params={"category": cats["chargers"].slug})
    body = r.json()
    assert body["total"] == 1
    facets = body["facets"]
    cat_counts = {c["id"]: c["count"] for c in facets["categories"]}
    assert cat_counts == {cats["chargers"].id: 1}

    buckets = {b["key"]: b["count"] for b in facets["price_buckets"]}
    assert buckets["0-1999"] == 1
    assert buckets.get("2000-4999", 0) == 0
    assert buckets.get("5000-9999", 0) == 0
    assert buckets.get("10000+", 0) == 0

    tags = {t["tag"]: t["count"] for t in facets["tags"]}
    assert tags == {"electronics": 1, "new": 1}


async def test_search_query_narrows_facets(client, db_session):
    _, cats, products = await _seed_catalog(db_session)
    r = await client.get("/v1/shop/products", params={"q": "Gift"})
    body = r.json()
    assert set(_ids(body)) == {products["vase"].id, products["kit"].id}
    facets = body["facets"]
    cat_counts = {c["id"]: c["count"] for c in facets["categories"]}
    assert cats["chargers"].id not in cat_counts
    assert cat_counts[cats["drink"].id] == 2


# ---------- 默认排序仍是 created_at desc ----------
async def test_default_sort_is_created_at_not_relevance(client, db_session):
    pt = await _platform(db_session)
    # created_at 显式错开：两次 commit 靠墙钟可能同毫秒打平，排序断言会抖
    from datetime import datetime, timedelta
    t0 = datetime(2026, 1, 1, 12, 0, 0)
    older = Product(tenant_id=pt.id, name="Alpha Mug", price_cents=100,
                    stock=1, payment_provider="stripe", created_at=t0)
    db_session.add(older)
    await db_session.commit()
    newer = Product(tenant_id=pt.id, name="Beta Mug", price_cents=100,
                    stock=1, payment_provider="stripe",
                    created_at=t0 + timedelta(minutes=1))
    db_session.add(newer)
    await db_session.commit()

    r = await client.get("/v1/shop/products", params={"q": "Mug"})
    names = _names(r.json())
    assert names[0] == "Beta Mug"
    assert names[1] == "Alpha Mug"

    r = await client.get("/v1/shop/products",
                         params={"q": "Mug", "sort": "relevance"})
    assert r.status_code == 200
    assert set(_names(r.json())) == {"Alpha Mug", "Beta Mug"}


# ---------- C1-6：SQLite 走 LIKE，不要求索引 ----------
async def test_sqlite_like_fallback_has_no_search_vector_column(db_engine):
    if db_engine.dialect.name != "sqlite":
        pytest.skip("this assertion is the sqlite path")

    def _cols(sync_conn):
        return {c["name"] for c in inspect(sync_conn).get_columns("products")}

    async with db_engine.connect() as conn:
        cols = await conn.run_sync(_cols)
    assert "search_vector" not in cols


def test_pg_index_existence_skipped_on_sqlite(db_engine):
    if db_engine.dialect.name == "sqlite":
        pytest.skip("index-existence asserts skipped on sqlite")
    insp = inspect(db_engine.sync_engine)
    names = {i["name"] for i in insp.get_indexes("products")}
    assert "ix_products_name_trgm" in names
    assert "ix_products_description_trgm" in names
    assert "ix_products_search_vector" in names


def test_migration_0094_sqlite_upgrade_skips_pg_bits(tmp_path):
    """SQLite 升级必须跳过 pg_trgm / GIN / generated tsvector。"""
    from importlib.machinery import SourceFileLoader
    from pathlib import Path

    from sqlalchemy import create_engine

    path = (Path(__file__).resolve().parents[1]
            / "alembic" / "versions" / "20260814_0094_product_search.py")
    mod = SourceFileLoader("rev_0094", str(path)).load_module()
    assert mod.revision == "0094"
    assert mod.down_revision == "0093"

    engine = create_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE products (id TEXT PRIMARY KEY, name TEXT, "
            "description TEXT, tags TEXT)"))
        mod.apply_upgrade(conn)
        cols = {c["name"] for c in inspect(conn).get_columns("products")}
        idx = {i["name"] for i in inspect(conn).get_indexes("products")}
    engine.dispose()
    assert "search_vector" not in cols
    assert "ix_products_name_trgm" not in idx
    assert "ix_products_search_vector" not in idx
