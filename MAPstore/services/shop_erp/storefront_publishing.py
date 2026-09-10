"""Transactional storefront draft, preview, release, restore and scheduling flow."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.infra.db import session_for, set_service_context
from app.infra.db_bindings import ERP
from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageDraft, ErpStorefrontPageRelease,
    ErpStorefrontPreview, ErpStorefrontPublicationSchedule,
)
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite

log = logging.getLogger(__name__)

MAX_MODULES = 40
MAX_LAYOUT_BYTES = 64 * 1024
MAX_NESTING = 8
MODULE_REGISTRY = {
    "hero": {"contexts": ("merchant", "self_operated", "platform"),
             "fields": ("title", "subtitle", "image_url", "cta_url")},
    "grid": {"contexts": ("merchant", "self_operated", "platform"),
             "fields": ("title", "columns")},
    "collection": {"contexts": ("merchant", "self_operated", "platform"),
                   "fields": ("title", "category_id", "limit")},
    "rich_text": {"contexts": ("merchant", "self_operated", "platform"),
                  "fields": ("text",)},
}
TEMPLATES = frozenset({"product_grid", "brand", "campaign"})


def _utcnow() -> datetime:
    return datetime.utcnow()


def _layout_error(message: str) -> None:
    raise HTTPException(422, message)


def _safe_url(value: object, field: str) -> None:
    if not value:
        return
    text = str(value).strip()
    if len(text) > 2048:
        _layout_error(f"{field} must be an http(s) URL")
    if text.startswith("/"):
        if text.startswith("//") or "\\" in text or any(ord(char) < 32 for char in text):
            _layout_error(f"{field} must be a safe relative URL")
        return
    if not text.startswith(("https://", "http://")):
        _layout_error(f"{field} must be an http(s) URL")


def _max_depth(value: object, depth: int = 0) -> int:
    if isinstance(value, dict):
        return max([depth, *(_max_depth(v, depth + 1) for v in value.values())])
    if isinstance(value, list):
        return max([depth, *(_max_depth(v, depth + 1) for v in value)])
    return depth


def validate_layout(*, schema_version: int, template: str, modules: list,
                    context: str) -> list[dict]:
    """Validate the versioned module contract before it reaches a release."""
    if schema_version != 1:
        _layout_error("unsupported storefront schema_version")
    if template not in TEMPLATES:
        _layout_error("unknown storefront template")
    if not isinstance(modules, list) or len(modules) > MAX_MODULES:
        _layout_error("invalid storefront module count")
    try:
        import json
        if len(json.dumps(modules, separators=(",", ":")).encode()) > MAX_LAYOUT_BYTES:
            _layout_error("storefront layout is too large")
    except (TypeError, ValueError):
        _layout_error("storefront layout must be JSON")
    if _max_depth(modules) > MAX_NESTING:
        _layout_error("storefront layout nesting is too deep")

    normalized: list[dict] = []
    ids: set[str] = set()
    for module in modules:
        if not isinstance(module, dict):
            _layout_error("every storefront module must be an object")
        module_id = str(module.get("id") or "").strip()
        kind = str(module.get("type") or "").strip()
        config = module.get("config")
        if not module_id or len(module_id) > 64 or not module_id.replace("-", "").replace("_", "").isalnum():
            _layout_error("invalid storefront module id")
        if module_id in ids:
            _layout_error("storefront module ids must be unique")
        ids.add(module_id)
        definition = MODULE_REGISTRY.get(kind)
        if definition is None or context not in definition["contexts"]:
            _layout_error("storefront module is not allowed in this context")
        if not isinstance(config, dict) or set(config) - set(definition["fields"]):
            _layout_error("invalid storefront module configuration")
        if kind == "rich_text":
            text = config.get("text", "")
            if not isinstance(text, str) or len(text) > 12_000 or "<" in text or ">" in text:
                _layout_error("rich_text accepts plain text only")
        if kind == "hero":
            for key in ("title", "subtitle"):
                if key in config and (not isinstance(config[key], str) or len(config[key]) > 500):
                    _layout_error(f"invalid hero {key}")
            _safe_url(config.get("image_url"), "hero.image_url")
            _safe_url(config.get("cta_url"), "hero.cta_url")
        if kind == "grid" and "columns" in config:
            if not isinstance(config["columns"], int) or not 1 <= config["columns"] <= 6:
                _layout_error("grid.columns must be between 1 and 6")
        if kind in {"grid", "collection"} and "title" in config:
            if not isinstance(config["title"], str) or len(config["title"]) > 500:
                _layout_error(f"invalid {kind} title")
        if kind == "collection":
            if "category_id" in config and (not isinstance(config["category_id"], str) or len(config["category_id"]) > 36):
                _layout_error("invalid collection.category_id")
            if "limit" in config and (not isinstance(config["limit"], int) or not 1 <= config["limit"] <= 48):
                _layout_error("collection.limit must be between 1 and 48")
        visibility = module.get("visibility", {})
        if not isinstance(visibility, dict) or set(visibility) - {"enabled", "countries"}:
            _layout_error("invalid storefront visibility rule")
        enabled = visibility.get("enabled", True)
        if not isinstance(enabled, bool):
            _layout_error("invalid storefront visibility enabled flag")
        countries = visibility.get("countries", [])
        if not isinstance(countries, list) or any(not isinstance(item, str) or len(item) != 2 for item in countries):
            _layout_error("invalid storefront visibility countries")
        normalized.append({"id": module_id, "type": kind, "config": config,
                           "visibility": {"enabled": enabled,
                                          "countries": [item.upper() for item in countries]}})
    return normalized


def release_dto(row: ErpStorefrontPageRelease) -> dict:
    return {"revision": row.release_revision,
            "release_revision": row.release_revision,
            "source_draft_revision": row.source_draft_revision,
            "source_release_revision": row.source_release_revision,
            "schema_version": row.schema_version, "template": row.template,
            "modules": row.modules or [], "kind": row.kind,
            "published_at": row.created_at.isoformat() if row.created_at else None}


def _draft_dto(row: ErpStorefrontPageDraft | None, page: ErpWebsitePage) -> dict:
    if row is None:
        return {"revision": 0, "schema_version": 1, "template": "product_grid",
                "modules": [], "migration_required": bool(page.content)}
    return {"revision": row.revision, "schema_version": row.schema_version,
            "template": row.template, "modules": row.modules or [],
            "migration_required": False}


async def _locked_page(db, *, tenant_id: str, page_id: str) -> ErpWebsitePage:
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.id == page_id, ErpWebsitePage.tenant_id == tenant_id).with_for_update())
    if page is None:
        raise HTTPException(404, "storefront page not found")
    return page


def _conflict(page: ErpWebsitePage, message: str) -> None:
    raise HTTPException(409, detail={"message": message,
                                     "current_revision": page.storefront_draft_revision,
                                     "current_published_revision": page.storefront_published_revision})


async def workspace(db, *, tenant_id: str, page_id: str, context: str) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    draft = await db.scalar(select(ErpStorefrontPageDraft).where(
        ErpStorefrontPageDraft.tenant_id == tenant_id,
        ErpStorefrontPageDraft.page_id == page_id))
    releases = (await db.scalars(select(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.tenant_id == tenant_id,
        ErpStorefrontPageRelease.page_id == page_id).order_by(
        ErpStorefrontPageRelease.release_revision.desc()).limit(1))).all()
    return {"page_id": page.id, "context": context, "draft": _draft_dto(draft, page),
            "published_revision": page.storefront_published_revision,
            "latest_release": release_dto(releases[0]) if releases else None,
            "module_registry": MODULE_REGISTRY, "templates": sorted(TEMPLATES),
            "schema_version": 1}


async def save_draft(db, *, tenant_id: str, page_id: str, base_revision: int,
                     schema_version: int, template: str, modules: list,
                     context: str, actor_id: str) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    draft = await db.scalar(select(ErpStorefrontPageDraft).where(
        ErpStorefrontPageDraft.tenant_id == tenant_id,
        ErpStorefrontPageDraft.page_id == page_id).with_for_update())
    actual = draft.revision if draft else 0
    if base_revision != actual:
        _conflict(page, "stale storefront draft revision")
    normalized = validate_layout(schema_version=schema_version, template=template,
                                modules=modules, context=context)
    if draft is None:
        draft = ErpStorefrontPageDraft(tenant_id=tenant_id, page_id=page_id)
        db.add(draft)
    draft.revision = actual + 1
    draft.schema_version = schema_version
    draft.template = template
    draft.modules = normalized
    draft.updated_by = actor_id
    page.storefront_draft_revision = draft.revision
    await db.flush()
    return _draft_dto(draft, page)


async def _release_from_draft(db, *, page: ErpWebsitePage,
                              draft: ErpStorefrontPageDraft, actor_id: str,
                              kind: str = "publish", source_release_revision: int | None = None) -> ErpStorefrontPageRelease:
    revision = int(page.storefront_release_counter or 0) + 1
    page.storefront_release_counter = revision
    release = ErpStorefrontPageRelease(
        tenant_id=page.tenant_id, page_id=page.id, release_revision=revision,
        source_draft_revision=draft.revision, source_release_revision=source_release_revision,
        schema_version=draft.schema_version, template=draft.template,
        modules=draft.modules or [], kind=kind, published_by=actor_id)
    db.add(release)
    await db.flush()
    return release


async def publish_draft(db, *, tenant_id: str, page_id: str, draft_revision: int,
                        expected_published_revision: int, context: str,
                        actor_id: str) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    if int(page.storefront_published_revision or 0) != expected_published_revision:
        _conflict(page, "published storefront revision changed")
    draft = await db.scalar(select(ErpStorefrontPageDraft).where(
        ErpStorefrontPageDraft.tenant_id == tenant_id,
        ErpStorefrontPageDraft.page_id == page_id).with_for_update())
    if draft is None or draft.revision != draft_revision:
        _conflict(page, "draft storefront revision changed")
    # Revalidate at the release boundary; a bad snapshot is never publishable.
    draft.modules = validate_layout(schema_version=draft.schema_version,
                                    template=draft.template, modules=draft.modules or [],
                                    context=context)
    release = await _release_from_draft(db, page=page, draft=draft, actor_id=actor_id)
    page.storefront_published_revision = release.release_revision
    page.status = "published"
    page.published_at = _utcnow()
    await db.flush()
    return {"published_revision": release.release_revision, "release": release_dto(release)}


async def list_releases(db, *, tenant_id: str, page_id: str,
                        offset: int = 0, limit: int = 50) -> dict:
    await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    offset = max(offset, 0)
    limit = min(max(limit, 1), 100)
    total = await db.scalar(select(__import__("sqlalchemy").func.count()).select_from(
        ErpStorefrontPageRelease).where(ErpStorefrontPageRelease.tenant_id == tenant_id,
                                        ErpStorefrontPageRelease.page_id == page_id))
    rows = (await db.scalars(select(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.tenant_id == tenant_id,
        ErpStorefrontPageRelease.page_id == page_id).order_by(
        ErpStorefrontPageRelease.release_revision.desc()).offset(offset).limit(limit))).all()
    return {"releases": [release_dto(row) for row in rows], "offset": offset,
            "limit": limit, "total": int(total or 0)}


async def restore_release(db, *, tenant_id: str, page_id: str, release_revision: int,
                          expected_published_revision: int, actor_id: str) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    if int(page.storefront_published_revision or 0) != expected_published_revision:
        _conflict(page, "published storefront revision changed")
    source = await db.scalar(select(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.tenant_id == tenant_id,
        ErpStorefrontPageRelease.page_id == page_id,
        ErpStorefrontPageRelease.release_revision == release_revision))
    if source is None:
        raise HTTPException(404, "storefront release not found")
    next_revision = int(page.storefront_release_counter or 0) + 1
    page.storefront_release_counter = next_revision
    release = ErpStorefrontPageRelease(
        tenant_id=tenant_id, page_id=page_id, release_revision=next_revision,
        source_draft_revision=source.source_draft_revision,
        source_release_revision=source.release_revision,
        schema_version=source.schema_version, template=source.template,
        modules=source.modules or [], kind="restore", published_by=actor_id)
    db.add(release)
    page.storefront_published_revision = next_revision
    page.status = "published"
    page.published_at = _utcnow()
    await db.flush()
    return {"published_revision": next_revision, "release": release_dto(release)}


async def schedule_release(db, *, tenant_id: str, page_id: str, release_revision: int | None,
                           expected_published_revision: int, publish_at: datetime,
                           actor_id: str, draft_revision: int | None = None,
                           context: str = "merchant", restore_at: datetime | None = None,
                           restore_release_revision: int | None = None) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    if int(page.storefront_published_revision or 0) != expected_published_revision:
        _conflict(page, "published storefront revision changed")
    if draft_revision is not None:
        draft = await db.scalar(select(ErpStorefrontPageDraft).where(
            ErpStorefrontPageDraft.tenant_id == tenant_id,
            ErpStorefrontPageDraft.page_id == page_id).with_for_update())
        if draft is None or draft.revision != draft_revision:
            _conflict(page, "draft storefront revision changed")
        draft.modules = validate_layout(schema_version=draft.schema_version,
                                        template=draft.template, modules=draft.modules or [],
                                        context=context)
        release = await _release_from_draft(db, page=page, draft=draft,
                                            actor_id=actor_id, kind="scheduled")
    else:
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == release_revision))
    if release is None:
        raise HTTPException(404, "storefront release not found")
    if publish_at <= _utcnow():
        raise HTTPException(422, "publish_at must be in the future")
    schedule = ErpStorefrontPublicationSchedule(
        tenant_id=tenant_id, page_id=page_id, release_revision=release.release_revision,
        expected_published_revision=expected_published_revision, publish_at=publish_at,
        created_by=actor_id)
    db.add(schedule)
    await db.flush()
    result = {"schedule_id": schedule.id, "release_revision": release.release_revision,
            "expected_published_revision": expected_published_revision,
            "publish_at": publish_at.isoformat(), "status": schedule.status}
    if restore_at is not None or restore_release_revision is not None:
        if restore_at is None or restore_release_revision is None or restore_at <= publish_at:
            raise HTTPException(422, "restore_at must follow publish_at with a restore_release_revision")
        restore = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == restore_release_revision))
        if restore is None:
            raise HTTPException(404, "restore storefront release not found")
        end_schedule = ErpStorefrontPublicationSchedule(
            tenant_id=tenant_id, page_id=page_id, release_revision=restore_release_revision,
            expected_published_revision=release.release_revision, publish_at=restore_at,
            created_by=actor_id)
        db.add(end_schedule)
        await db.flush()
        result["restore_schedule_id"] = end_schedule.id
    return result


_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


async def create_site(db, *, tenant_id: str, code: str, name: str) -> dict:
    code = code.strip().lower()
    name = name.strip()
    if not _CODE.fullmatch(code) or not name or len(name) > 128:
        raise HTTPException(422, "invalid storefront site code or name")
    existing = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id, ErpWebsiteSite.code == code).with_for_update())
    if existing:
        raise HTTPException(409, "storefront site code already exists")
    has_site = await db.scalar(select(ErpWebsiteSite.id).where(
        ErpWebsiteSite.tenant_id == tenant_id).limit(1))
    site = ErpWebsiteSite(tenant_id=tenant_id, code=code, name=name,
                          status="published", is_default=has_site is None)
    db.add(site)
    await db.flush()
    return {"id": site.id, "code": site.code, "name": site.name,
            "status": site.status, "is_default": bool(site.is_default)}


async def create_page(db, *, tenant_id: str, site_id: str, slug: str, title: str,
                      template: str = "product_grid") -> dict:
    slug = slug.strip().lower().strip("/")
    title = title.strip()
    if not _CODE.fullmatch(slug) or not title or len(title) > 255 or template not in TEMPLATES:
        raise HTTPException(422, "invalid storefront page slug or title")
    site = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id, ErpWebsiteSite.id == site_id).with_for_update())
    if site is None:
        raise HTTPException(404, "storefront site not found")
    existing = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tenant_id, ErpWebsitePage.site_id == site_id,
        ErpWebsitePage.slug == slug))
    if existing:
        raise HTTPException(409, "storefront page slug already exists")
    page = ErpWebsitePage(tenant_id=tenant_id, site_id=site_id, slug=slug,
                          title=title, page_type="home" if slug == "home" else "custom",
                          status="draft")
    db.add(page)
    await db.flush()
    db.add(ErpStorefrontPageDraft(tenant_id=tenant_id, page_id=page.id, revision=0,
                                  schema_version=1, template=template, modules=[]))
    await db.flush()
    return {"id": page.id, "site_id": page.site_id, "slug": page.slug,
            "title": page.title, "status": page.status,
            "draft_revision": 0, "published_revision": 0, "template": template}


async def create_preview(db, *, tenant_id: str, page_id: str, draft_revision: int,
                         context: str, actor_id: str, ttl_seconds: int) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    draft = await db.scalar(select(ErpStorefrontPageDraft).where(
        ErpStorefrontPageDraft.tenant_id == tenant_id,
        ErpStorefrontPageDraft.page_id == page_id))
    if draft is None or draft.revision != draft_revision:
        _conflict(page, "draft storefront revision changed")
    normalized = validate_layout(schema_version=draft.schema_version, template=draft.template,
                                modules=draft.modules or [], context=context)
    ttl = min(max(ttl_seconds, 60), 86_400)
    token = secrets.token_urlsafe(32)
    preview = ErpStorefrontPreview(
        tenant_id=tenant_id, page_id=page_id, source_revision=draft.revision,
        schema_version=draft.schema_version, template=draft.template, modules=normalized,
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=_utcnow() + timedelta(seconds=ttl), created_by=actor_id)
    db.add(preview)
    await db.flush()
    return {"preview_id": preview.id, "token": token,
            "expires_at": preview.expires_at.isoformat(), "source_revision": draft.revision}


async def resolve_preview(db, *, token: str) -> dict:
    digest = hashlib.sha256(token.encode()).hexdigest()
    preview = await db.scalar(select(ErpStorefrontPreview).where(
        ErpStorefrontPreview.token_hash == digest,
        ErpStorefrontPreview.revoked_at.is_(None),
        ErpStorefrontPreview.expires_at > _utcnow()))
    if preview is None:
        raise HTTPException(404, "storefront preview not found")
    return {"page_id": preview.page_id, "tenant_id": preview.tenant_id,
            "source_revision": preview.source_revision,
            "schema_version": preview.schema_version, "template": preview.template,
            "modules": preview.modules or [], "expires_at": preview.expires_at.isoformat()}


async def revoke_preview(db, *, tenant_id: str, page_id: str, preview_id: str) -> None:
    preview = await db.scalar(select(ErpStorefrontPreview).where(
        ErpStorefrontPreview.id == preview_id,
        ErpStorefrontPreview.tenant_id == tenant_id,
        ErpStorefrontPreview.page_id == page_id).with_for_update())
    if preview is None:
        raise HTTPException(404, "storefront preview not found")
    preview.revoked_at = _utcnow()
    await db.flush()


async def run_due_publications(db, *, now: datetime | None = None, limit: int = 100) -> dict:
    now = now or _utcnow()
    ids = (await db.scalars(select(ErpStorefrontPublicationSchedule.id).where(
        ErpStorefrontPublicationSchedule.status == "scheduled",
        ErpStorefrontPublicationSchedule.publish_at <= now).order_by(
        ErpStorefrontPublicationSchedule.publish_at).limit(min(max(limit, 1), 500)))).all()
    executed = conflicted = 0
    for schedule_id in ids:
        schedule = await db.scalar(select(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.id == schedule_id).with_for_update(skip_locked=True))
        if schedule is None or schedule.status != "scheduled":
            continue
        page = await _locked_page(db, tenant_id=schedule.tenant_id, page_id=schedule.page_id)
        if int(page.storefront_published_revision or 0) != schedule.expected_published_revision:
            schedule.status = "conflict"
            schedule.conflict_reason = "published revision changed after scheduling"
            schedule.executed_at = now
            conflicted += 1
            continue
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == schedule.tenant_id,
            ErpStorefrontPageRelease.page_id == schedule.page_id,
            ErpStorefrontPageRelease.release_revision == schedule.release_revision))
        if release is None:
            schedule.status = "conflict"
            schedule.conflict_reason = "scheduled release no longer exists"
            schedule.executed_at = now
            conflicted += 1
            continue
        page.storefront_published_revision = release.release_revision
        page.status = "published"
        page.published_at = now
        schedule.status = "executed"
        schedule.executed_at = now
        executed += 1
    if ids:
        await db.commit()
    return {"scanned": len(ids), "executed": executed, "conflicted": conflicted}


async def storefront_publication_loop() -> None:
    """Every ERP replica may poll; row locks make due publications single-execution."""
    while True:
        try:
            async with session_for(ERP) as db:
                # Keep this explicit even though session_for currently sets it;
                # scheduled publication must never depend on an implicit RLS path.
                await set_service_context(db)
                result = await run_due_publications(db)
                if result["executed"] or result["conflicted"]:
                    log.info("storefront scheduled publications %s", result)
        except Exception:  # noqa: BLE001 - retry safely on the next tick
            log.exception("storefront publication scheduler failed")
        await asyncio.sleep(15)
