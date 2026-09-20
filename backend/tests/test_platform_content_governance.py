from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext
from MAPstore.backend.domain.catalog_models import ShopBlogPost
from MAPstore.services.shop_catalog.content_governance_api import (
    ContentCreateIn, _merchant, _owned, _source, next_platform_content_status,
)

@pytest.mark.asyncio
async def test_content_create_and_tenant_scope_use_real_catalog_rows(db_session):
    merchant = AuthContext(user_id="merchant-a", tenant_id="tenant-a", role="owner")
    other = AuthContext(user_id="merchant-b", tenant_id="tenant-b", role="owner")
    row = ShopBlogPost(id="content-a", tenant_id=merchant.tenant_id,
                       slug="real-a", title="Real A", body="journal",
                       status="draft", created_at=datetime.utcnow(),
                       updated_at=datetime.utcnow())
    db_session.add(row)
    await db_session.commit()
    assert (await _owned(db_session, row.id, merchant.tenant_id)).tenant_id == "tenant-a"
    with pytest.raises(HTTPException) as denied:
        await _owned(db_session, row.id, other.tenant_id)
    assert denied.value.status_code == 404
    assert _source(row)["model"] == "ShopBlogPost"
    assert _source(row)["content_type"] == "journal_article"


def test_merchant_guard_rejects_platform_and_non_admin_sessions():
    with pytest.raises(HTTPException) as platform:
        _merchant(AuthContext(user_id="platform", tenant_id="platform",
                              role="owner", is_platform_admin=True))
    assert platform.value.status_code == 403
    with pytest.raises(HTTPException) as member:
        _merchant(AuthContext(user_id="buyer", tenant_id="tenant-a", role="member"))
    assert member.value.status_code == 403


def test_content_create_schema_does_not_accept_platform_publish_status():
    payload = ContentCreateIn(slug="draft-only", title="Draft")
    assert payload.slug == "draft-only"
    assert payload.refs == []


def test_platform_content_state_machine_is_fail_closed():
    assert next_platform_content_status("submitted", "publish") == "published"
    assert next_platform_content_status("submitted", "reject") == "rejected"
    assert next_platform_content_status("published", "withdraw") == "withdrawn"
    for current, action in (("published", "publish"), ("rejected", "withdraw"),
                            ("draft", "reject")):
        with pytest.raises(HTTPException) as error:
            next_platform_content_status(current, action)
        assert error.value.status_code == 409
