"""批次 C · C0：搜索词必须独立落表，不能只埋在 analytics JSON 里。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.commerce_order_models import ShopSearchQuery
from MAPstore.services.shop_order.search_queries import (
    normalize_query, parse_results_count,
)


async def _ensure_platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


def test_normalize_query_strips_and_lowers():
    raw, norm = normalize_query("  Tea   CUP  ")
    assert raw == "Tea CUP"
    assert norm == "tea cup"


def test_normalize_query_empty_is_discarded():
    assert normalize_query("   ") == ("", "")
    assert normalize_query(None) == ("", "")


def test_results_count_unknown_is_minus_one_not_zero():
    assert parse_results_count({}) == -1
    assert parse_results_count({"query": "x"}) == -1
    assert parse_results_count({"results_count": "nope"}) == -1
    assert parse_results_count({"results_count": -3}) == -1
    assert parse_results_count({"results_count": 0}) == 0
    assert parse_results_count({"results_count": 12}) == 12


@pytest.mark.asyncio
async def test_search_event_writes_query_row(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-q1",
        "path": "/search?q=teapot",
        "meta": {"query": "Teapot", "results_count": 3}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-q1"))
    assert row is not None
    assert row.query == "Teapot"
    assert row.query_norm == "teapot"
    assert row.results_count == 3
    assert row.clicked_product_id == ""
    assert row.env == "test"


@pytest.mark.asyncio
async def test_search_without_results_count_is_unknown_not_zero(
        client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-unknown",
        "meta": {"query": "cup"}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-unknown"))
    assert row.results_count == -1


@pytest.mark.asyncio
async def test_zero_result_search_is_recorded_as_zero(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-zero",
        "meta": {"query": "unicorn-sku", "results_count": 0}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-zero"))
    assert row.results_count == 0
    assert row.query_norm == "unicorn-sku"


@pytest.mark.asyncio
async def test_empty_query_does_not_write_a_row(client, db_session):
    await _ensure_platform(db_session)
    r = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-empty",
        "meta": {"query": "   "}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-empty"))
    assert row is None


@pytest.mark.asyncio
async def test_search_click_fills_first_unclicked_row(client, db_session):
    await _ensure_platform(db_session)
    await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "s-click",
        "meta": {"query": "mug", "results_count": 2}})
    r = await client.post("/v1/shop/track", json={
        "event": "search_click", "session_id": "s-click",
        "product_id": "prod-1", "meta": {"query": "Mug"}})
    assert r.status_code == 204, r.text
    row = await db_session.scalar(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-click"))
    assert row.clicked_product_id == "prod-1"

    # 第二次点击不覆盖——先点才是这条结果里用户认为相关的那件
    await client.post("/v1/shop/track", json={
        "event": "search_click", "session_id": "s-click",
        "product_id": "prod-2", "meta": {"query": "mug"}})
    await db_session.refresh(row)
    assert row.clicked_product_id == "prod-1"


@pytest.mark.asyncio
async def test_two_searches_same_session_are_two_rows(client, db_session):
    await _ensure_platform(db_session)
    for _ in range(2):
        await client.post("/v1/shop/track", json={
            "event": "search", "session_id": "s-twice",
            "meta": {"query": "bowl", "results_count": 1}})
    n = len((await db_session.scalars(select(ShopSearchQuery).where(
        ShopSearchQuery.session_id == "s-twice"))).all())
    assert n == 2
