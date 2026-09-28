from datetime import timedelta

import pytest
from fastapi import HTTPException

from MAPstore.backend.domain.erp_models import ErpWebsitePage
from MAPstore.services.shop_erp.storefront_publishing import (
    _utcnow, create_preview, publish_draft, resolve_preview, revoke_preview,
    run_due_publications, save_draft, schedule_release, validate_layout,
)


def _modules(title="Welcome"):
    return [{"id": "hero-1", "type": "hero", "config": {"title": title},
             "visibility": {"enabled": True, "countries": []}}]


async def _page(db_session):
    from MAPstore.services.shop_erp.storefront_publishing import create_site
    site = await create_site(db_session, tenant_id="store-a", code="main", name="Store A")
    page = ErpWebsitePage(tenant_id="store-a", site_id="site-a", slug="home",
                          title="Home", status="draft")
    page.site_id = site["id"]
    db_session.add(page)
    await db_session.commit()
    return page


def test_layout_rejects_html_and_retains_explicit_hidden_state():
    with pytest.raises(HTTPException, match="rich_text"):
        validate_layout(schema_version=1, template="product_grid", context="merchant",
                        modules=[{"id": "copy", "type": "rich_text",
                                  "config": {"text": "<script>alert(1)</script>"},
                                  "visibility": {"enabled": True, "countries": []}}])
    layout = validate_layout(schema_version=1, template="product_grid", context="merchant",
                             modules=[{"id": "hero", "type": "hero",
                                       "config": {"title": "Hidden"},
                                       "visibility": {"enabled": False, "countries": ["us"]}}])
    assert layout[0]["visibility"] == {"enabled": False, "countries": ["US"]}


@pytest.mark.asyncio
async def test_draft_release_preview_and_stale_schedule_do_not_overwrite(db_session):
    page = await _page(db_session)
    page_id = page.id
    saved = await save_draft(db_session, tenant_id="store-a", page_id=page_id,
                             base_revision=0, schema_version=1, template="product_grid",
                             modules=_modules(), context="merchant", actor_id="operator-a")
    await db_session.commit()
    assert saved["revision"] == 1
    with pytest.raises(HTTPException) as stale:
        await save_draft(db_session, tenant_id="store-a", page_id=page_id,
                         base_revision=0, schema_version=1, template="product_grid",
                         modules=_modules("Stale"), context="merchant", actor_id="operator-b")
    assert stale.value.status_code == 409
    await db_session.rollback()

    first = await publish_draft(db_session, tenant_id="store-a", page_id=page_id,
                                draft_revision=1, expected_published_revision=0,
                                context="merchant", actor_id="operator-a")
    await db_session.commit()
    assert first["published_revision"] == 1
    from MAPstore.services.shop_erp.storefront_publishing import list_releases
    releases = await list_releases(db_session, tenant_id="store-a", page_id=page_id)
    assert releases["releases"][0]["revision"] == 1
    assert releases["releases"][0]["release_revision"] == 1
    scheduled = await schedule_release(
        db_session, tenant_id="store-a", page_id=page_id, release_revision=1,
        expected_published_revision=1, publish_at=_utcnow() + timedelta(minutes=5),
        actor_id="operator-a")
    await db_session.commit()

    updated = await save_draft(db_session, tenant_id="store-a", page_id=page_id,
                               base_revision=1, schema_version=1, template="product_grid",
                               modules=_modules("New"), context="merchant", actor_id="operator-a")
    second = await publish_draft(db_session, tenant_id="store-a", page_id=page_id,
                                 draft_revision=updated["revision"], expected_published_revision=1,
                                 context="merchant", actor_id="operator-a")
    await db_session.commit()
    assert second["published_revision"] == 2

    from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPublicationSchedule
    from sqlalchemy import select
    row = await db_session.scalar(select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.id == scheduled["schedule_id"]))
    row.publish_at = _utcnow() - timedelta(seconds=1)
    await db_session.commit()
    outcome = await run_due_publications(db_session)
    assert outcome == {"scanned": 1, "executed": 0, "conflicted": 1}
    await db_session.refresh(page)
    assert page.storefront_published_revision == 2

    preview = await create_preview(db_session, tenant_id="store-a", page_id=page_id,
                                   draft_revision=updated["revision"], context="merchant",
                                   actor_id="operator-a", ttl_seconds=60)
    await db_session.commit()
    assert (await resolve_preview(db_session, token=preview["token"]))["source_revision"] == 2
    await revoke_preview(db_session, tenant_id="store-a", page_id=page_id,
                         preview_id=preview["preview_id"])
    await db_session.commit()
    with pytest.raises(HTTPException) as revoked:
        await resolve_preview(db_session, token=preview["token"])
    assert revoked.value.status_code == 404


@pytest.mark.asyncio
async def test_schedule_freezes_draft_and_conditions_activity_end_restore(db_session):
    page = await _page(db_session)
    page_id = page.id
    draft = await save_draft(db_session, tenant_id="store-a", page_id=page_id,
                             base_revision=0, schema_version=1, template="campaign",
                             modules=_modules("Campaign"), context="merchant", actor_id="operator-a")
    live = await publish_draft(db_session, tenant_id="store-a", page_id=page_id,
                               draft_revision=draft["revision"], expected_published_revision=0,
                               context="merchant", actor_id="operator-a")
    campaign = await save_draft(db_session, tenant_id="store-a", page_id=page_id,
                                base_revision=draft["revision"], schema_version=1, template="campaign",
                                modules=_modules("Campaign two"), context="merchant", actor_id="operator-a")
    scheduled = await schedule_release(
        db_session, tenant_id="store-a", page_id=page_id, release_revision=None,
        draft_revision=campaign["revision"], expected_published_revision=live["published_revision"],
        publish_at=_utcnow() + timedelta(minutes=10), restore_at=_utcnow() + timedelta(minutes=20),
        restore_release_revision=live["published_revision"], actor_id="operator-a", context="merchant")
    await db_session.commit()
    assert scheduled["release_revision"] == 2
    assert scheduled["restore_schedule_id"]


@pytest.mark.asyncio
async def test_create_site_and_page_are_tenant_owned(db_session):
    from MAPstore.services.shop_erp.storefront_publishing import create_page, create_site
    site = await create_site(db_session, tenant_id="store-a", code="main", name="Main store")
    page = await create_page(db_session, tenant_id="store-a", site_id=site["id"],
                             slug="home", title="Home")
    await db_session.commit()
    assert page["site_id"] == site["id"]
    with pytest.raises(HTTPException) as foreign:
        await create_page(db_session, tenant_id="store-b", site_id=site["id"],
                          slug="other", title="Other")
    assert foreign.value.status_code == 404


def test_parse_time_normalizes_offsets_to_utc_naive():
    from MAPstore.services.shop_erp.storefront_internal_api import _parse_time
    assert _parse_time("2026-09-10T08:00:00+08:00", "publish_at") == _parse_time(
        "2026-09-10T00:00:00Z", "publish_at")
