"""商家文章内容治理：复用 ShopBlogPost 与 ShopBlogProductLink。"""
from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.backend.domain.catalog_models import ShopBlogPost
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.services.shop_catalog.api import get_db
from MAPstore.services.shop_catalog.content_products_api import (
    ProductReferenceIn, _public_links, _reference_public, _validate_references,
)

log = logging.getLogger("api.shop.content_governance")
router = APIRouter(prefix="/v1/erp/content-governance", tags=["merchant-content-governance"])
PLATFORM_CONTENT_TRANSITIONS = {
    "publish": ("submitted", "published"),
    "reject": ("submitted", "rejected"),
    "withdraw": ("published", "withdrawn"),
}


def next_platform_content_status(current: str, action: str) -> str:
    transition = PLATFORM_CONTENT_TRANSITIONS.get(action)
    if transition is None:
        raise HTTPException(404, "content governance action not found")
    expected, target = transition
    if current != expected:
        raise HTTPException(409, f"cannot {action} content from {current}")
    return target


class ContentCreateIn(BaseModel):
    slug: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    excerpt: str = Field(default="", max_length=10000)
    body: str = Field(default="", max_length=500000)
    cover_url: str = Field(default="", max_length=512)
    author: str = Field(default="", max_length=64)
    tag: str = Field(default="", max_length=64)
    titles: dict[str, str] = Field(default_factory=dict)
    excerpts: dict[str, str] = Field(default_factory=dict)
    bodies: dict[str, str] = Field(default_factory=dict)
    refs: list[ProductReferenceIn] = Field(default_factory=list, max_length=12)


class ContentUpdateIn(BaseModel):
    slug: str | None = Field(default=None, min_length=1, max_length=128)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    excerpt: str | None = Field(default=None, max_length=10000)
    body: str | None = Field(default=None, max_length=500000)
    cover_url: str | None = Field(default=None, max_length=512)
    author: str | None = Field(default=None, max_length=64)
    tag: str | None = Field(default=None, max_length=64)
    titles: dict[str, str] | None = None
    excerpts: dict[str, str] | None = None
    bodies: dict[str, str] | None = None
    refs: list[ProductReferenceIn] | None = Field(default=None, max_length=12)


class DecisionIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


def _merchant(auth: AuthContext) -> None:
    if auth.is_platform_admin or not auth.is_admin:
        raise HTTPException(403, "merchant content access required")


def _source(row: ShopBlogPost) -> dict:
    return {
        "model": "ShopBlogPost",
        "content_type": "journal_article",
        "owner_tenant_id": row.tenant_id,
        "author": row.author or "",
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


async def _refs(db, row: ShopBlogPost) -> list[ShopBlogProductLink]:
    return list((await db.scalars(select(ShopBlogProductLink).where(
        ShopBlogProductLink.tenant_id == row.tenant_id,
        ShopBlogProductLink.post_id == row.id).order_by(
            ShopBlogProductLink.created_at, ShopBlogProductLink.id))).all())


async def _snapshot(db, row: ShopBlogPost, *, with_links: bool = True) -> dict:
    links = await _refs(db, row)
    availability = await _public_links(
        db, links, lang="en", country=None, zone_id=None) if with_links else []
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "slug": row.slug,
        "title": row.title,
        "excerpt": row.excerpt,
        "body": row.body,
        "cover_url": row.cover_url,
        "author": row.author,
        "tag": row.tag,
        "titles": row.titles or {},
        "excerpts": row.excerpts or {},
        "bodies": row.bodies or {},
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "source": _source(row),
        "links": availability,
        "link_refs": [_reference_public(link) for link in links],
    }


async def _audit(auth: AuthContext, row: ShopBlogPost, action: str,
                 *, before: str = "", reason: str = "") -> None:
    """Persist provenance through the existing ERP audit authority, best effort."""
    try:
        from MAPstore.runtime.erp_events_client import commerce_erp_events_client
        await commerce_erp_events_client.record_audit(
            tenant_id=row.tenant_id, actor_id=auth.user_id,
            actor_kind=auth.actor_kind, action=f"content.{action}",
            entity_type="shop_blog_post", entity_id=row.id,
            before={"status": before} if before else None,
            after={"status": row.status},
            metadata={"source": "merchant_content_governance",
                      "reason": reason, "content_model": "ShopBlogPost"},
        )
    except Exception:
        log.exception("content audit delivery failed after post %s", row.id)


async def _replace_links(db, row: ShopBlogPost, refs: list[ProductReferenceIn],
                         tenant_id: str) -> None:
    if any(ref.merchant_tenant_id != tenant_id for ref in refs):
        raise HTTPException(403, "content references must belong to current merchant")
    await _validate_references(db, refs)
    existing = list((await db.scalars(select(ShopBlogProductLink).where(
        ShopBlogProductLink.tenant_id == tenant_id,
        ShopBlogProductLink.post_id == row.id))).all())
    for link in existing:
        await db.delete(link)
    await db.flush()
    for ref in refs:
        db.add(ShopBlogProductLink(
            tenant_id=tenant_id, post_id=row.id,
            merchant_tenant_id=ref.merchant_tenant_id,
            product_id=ref.product_id, variant_id=ref.variant_id or ""))


@router.get("")
async def merchant_content_list(
        status: str = Query("", max_length=16),
        page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(20, ge=1, le=100),
        auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    _merchant(auth)
    stmt = select(ShopBlogPost).where(ShopBlogPost.tenant_id == auth.tenant_id)
    count_stmt = select(func.count()).select_from(ShopBlogPost).where(
        ShopBlogPost.tenant_id == auth.tenant_id)
    if status:
        if status not in {"draft", "submitted", "published", "rejected", "withdrawn"}:
            raise HTTPException(422, "invalid content status")
        stmt = stmt.where(ShopBlogPost.status == status)
        count_stmt = count_stmt.where(ShopBlogPost.status == status)
    total = int(await db.scalar(count_stmt) or 0)
    offset = (page - 1) * page_size
    rows = (await db.scalars(stmt.order_by(
        ShopBlogPost.updated_at.desc(), ShopBlogPost.id.desc()).offset(offset).limit(page_size))).all()
    return {"items": [await _snapshot(db, row, with_links=False) for row in rows],
            "page": page, "page_size": page_size, "total": total,
            "has_more": offset + len(rows) < total}


@router.post("")
async def merchant_content_create(body: ContentCreateIn,
                                  auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db)):
    _merchant(auth)
    refs = body.refs
    await _validate_references(db, refs)
    if any(ref.merchant_tenant_id != auth.tenant_id for ref in refs):
        raise HTTPException(403, "content references must belong to current merchant")
    row = ShopBlogPost(tenant_id=auth.tenant_id, status="draft",
                       **body.model_dump(exclude={"refs"}))
    db.add(row)
    try:
        await db.flush()
        await _replace_links(db, row, refs, auth.tenant_id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "content slug already exists") from exc
    await _audit(auth, row, "created")
    return await _snapshot(db, row)


async def _owned(db, post_id: str, tenant_id: str) -> ShopBlogPost:
    row = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.id == post_id, ShopBlogPost.tenant_id == tenant_id))
    if not row:
        raise HTTPException(404, "content not found")
    return row


@router.get("/{post_id}")
async def merchant_content_detail(post_id: str, auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db)):
    _merchant(auth)
    return await _snapshot(db, await _owned(db, post_id, auth.tenant_id))


@router.put("/{post_id}")
async def merchant_content_update(post_id: str, body: ContentUpdateIn,
                                  auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db)):
    _merchant(auth)
    row = await _owned(db, post_id, auth.tenant_id)
    if row.status not in {"draft", "rejected", "withdrawn"}:
        raise HTTPException(409, "submitted or published content is locked")
    values = body.model_dump(exclude_unset=True, exclude={"refs"})
    for key, value in values.items():
        setattr(row, key, value)
    if body.refs is not None:
        await _replace_links(db, row, body.refs, auth.tenant_id)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "content slug already exists") from exc
    await _audit(auth, row, "updated")
    return await _snapshot(db, row)


@router.post("/{post_id}/submit")
async def merchant_content_submit(post_id: str, auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db)):
    _merchant(auth)
    row = await _owned(db, post_id, auth.tenant_id)
    if row.status not in {"draft", "rejected", "withdrawn"}:
        raise HTTPException(409, "content cannot be submitted from current status")
    before = row.status
    row.status = "submitted"
    row.published_at = None
    await db.commit()
    await _audit(auth, row, "submitted", before=before)
    return await _snapshot(db, row)


@router.delete("/{post_id}")
async def merchant_content_delete(post_id: str, auth: AuthContext = Depends(get_auth),
                                  db=Depends(get_db)):
    _merchant(auth)
    row = await _owned(db, post_id, auth.tenant_id)
    if row.status not in {"draft", "rejected", "withdrawn"}:
        raise HTTPException(409, "submitted or published content cannot be deleted")
    await db.delete(row)
    await db.commit()
    await _audit(auth, row, "deleted", before=row.status)
    return {"ok": True, "id": post_id}
