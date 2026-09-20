"""Transactional storefront draft, preview, release, restore and scheduling flow."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import and_, select, update, func
from sqlalchemy.exc import IntegrityError

from thor_platform.db import session_for, set_service_context
from thor_platform.db_bindings import ERP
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
             "fields": ("title", "columns", "collection_handle", "activity_handle")},
    "collection": {"contexts": ("merchant", "self_operated", "platform"),
                   "fields": ("title", "category_id", "limit", "collection_handle", "activity_handle")},
    "rich_text": {"contexts": ("merchant", "self_operated", "platform"),
                  "fields": ("text",)},
}
TEMPLATES = frozenset({"product_grid", "brand", "campaign"})


def _utcnow() -> datetime:
    return datetime.utcnow()


def _blocking_error(status: int, code: str, message: str, *, path: str = "",
                    **extra) -> None:
    detail = {"code": code, "reason": message, "message": message}
    if path:
        detail["path"] = path
    detail.update(extra)
    raise HTTPException(status, detail=detail)


def _layout_error(message: str, code: str = "invalid_layout", path: str = "") -> None:
    _blocking_error(422, code, message, path=path)


def _safe_url(value: object, field: str) -> None:
    if not value:
        return
    text = str(value).strip()
    if len(text) > 2048:
        _layout_error(f"{field} must be an http(s) URL", "invalid_resource_url", field)
    if text.startswith("/"):
        if text.startswith("//") or "\\" in text or any(ord(char) < 32 for char in text):
            _layout_error(f"{field} must be a safe relative URL", "invalid_resource_url", field)
        return
    if not text.startswith(("https://", "http://")):
        _layout_error(f"{field} must be an http(s) URL", "invalid_resource_url", field)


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
        for key in ("collection_handle", "activity_handle"):
            if key in config and (not isinstance(config[key], str)
                                  or len(config[key]) > 64
                                  or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", config[key].strip().lower())):
                _layout_error(f"invalid {kind}.{key}")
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
            # A release is immutable.  This is the authenticated ERP user who
            # created this snapshot, not the scheduler that may later point a
            # page at it.
            "published_by": row.published_by,
            "published_at": row.created_at.isoformat() if row.created_at else None}


def _change_value(value: object) -> str:
    """Small, deterministic display value for an audited immutable snapshot."""
    import json
    text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return text if len(text) <= 180 else text[:177] + "..."


def summarize_release_diff(base: dict, target: dict) -> dict:
    """Explain layout changes using release JSON only; draft state is never read."""
    changes: list[dict] = []
    if base.get("template") != target.get("template"):
        changes.append({"kind": "template_changed", "message": "模板从 %s 变为 %s" % (
            base.get("template") or "空白", target.get("template") or "空白")})

    base_modules = base.get("modules") or []
    target_modules = target.get("modules") or []
    before = {str(module.get("id")): (index, module) for index, module in enumerate(base_modules)
              if isinstance(module, dict) and module.get("id")}
    after = {str(module.get("id")): (index, module) for index, module in enumerate(target_modules)
             if isinstance(module, dict) and module.get("id")}
    added = removed = changed = moved = 0

    for module_id, (index, module) in after.items():
        if module_id not in before:
            added += 1
            changes.append({"kind": "module_added", "module_id": module_id,
                            "module_type": module.get("type"), "position": index + 1,
                            "message": "新增 %s 模块" % (module.get("type") or "未知")})
    for module_id, (index, module) in before.items():
        if module_id not in after:
            removed += 1
            changes.append({"kind": "module_removed", "module_id": module_id,
                            "module_type": module.get("type"), "position": index + 1,
                            "message": "移除 %s 模块" % (module.get("type") or "未知")})
    for module_id in sorted(set(before) & set(after)):
        before_index, before_module = before[module_id]
        after_index, after_module = after[module_id]
        module_changed = False
        if before_module.get("type") != after_module.get("type"):
            changes.append({"kind": "module_type_changed", "module_id": module_id,
                            "message": "模块类型从 %s 变为 %s" % (
                                before_module.get("type") or "未知", after_module.get("type") or "未知")})
            module_changed = True
        before_config = before_module.get("config") if isinstance(before_module.get("config"), dict) else {}
        after_config = after_module.get("config") if isinstance(after_module.get("config"), dict) else {}
        for field in sorted(set(before_config) | set(after_config)):
            if before_config.get(field) != after_config.get(field):
                changes.append({"kind": "module_config_changed", "module_id": module_id,
                                "field": field, "before": _change_value(before_config.get(field)),
                                "after": _change_value(after_config.get(field)),
                                "message": "模块配置 %s 已修改" % field})
                module_changed = True
        if before_module.get("visibility") != after_module.get("visibility"):
            changes.append({"kind": "module_visibility_changed", "module_id": module_id,
                            "message": "模块可见范围已修改"})
            module_changed = True
        if before_index != after_index:
            moved += 1
            changes.append({"kind": "module_moved", "module_id": module_id,
                            "from_position": before_index + 1, "to_position": after_index + 1,
                            "message": "模块从位置 %s 移至 %s" % (before_index + 1, after_index + 1)})
        if module_changed:
            changed += 1
    return {"summary": {"template_changed": base.get("template") != target.get("template"),
                         "modules_added": added, "modules_removed": removed,
                         "modules_changed": changed, "modules_reordered": moved},
            "changes": changes}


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
    raise HTTPException(409, detail={"code": "revision_conflict", "reason": message,
                                     "message": message,
                                     "current_revision": page.storefront_draft_revision,
                                     "current_published_revision": page.storefront_published_revision})


async def _validate_site_market_config(db, *, page: ErpWebsitePage) -> None:
    site = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.id == page.site_id,
        ErpWebsiteSite.tenant_id == page.tenant_id))
    if site is None:
        _blocking_error(422, "market_config_missing", "storefront site configuration is missing",
                        path="site_id")
    if site.status != "published":
        _blocking_error(422, "market_config_unavailable",
                        "storefront site is not published", path="site.status")
    locales = [str(value).strip() for value in (site.locales or []) if str(value).strip()]
    currencies = [str(value).strip().upper() for value in (site.currencies or []) if str(value).strip()]
    # Older sites predate the explicit market matrix. Preserve those rows, but
    # once either side is configured, require a complete and self-consistent pair.
    if not locales and not currencies:
        return
    if not locales:
        _blocking_error(422, "market_config_missing", "storefront locales are required",
                        path="site.locales")
    if not currencies:
        _blocking_error(422, "market_config_missing", "storefront currencies are required",
                        path="site.currencies")
    if site.default_locale not in locales:
        _blocking_error(422, "market_config_invalid",
                        "default locale is not enabled for the storefront",
                        path="site.default_locale")
    if any(len(value) != 3 or not value.isalpha() for value in currencies):
        _blocking_error(422, "market_config_invalid",
                        "storefront currencies must be ISO currency codes",
                        path="site.currencies")


async def _validate_catalog_bindings(*, tenant_id: str, modules: list,
                                     catalog_db=None) -> None:
    category_ids = {str(module.get("config", {}).get("category_id") or "")
                    for module in modules
                    if isinstance(module, dict) and module.get("type") == "collection"}
    category_ids.discard("")
    if not category_ids:
        return
    if catalog_db is not None:
        from MAPstore.backend.domain.catalog_models import ShopCategory
        rows = (await catalog_db.scalars(select(ShopCategory).where(
            ShopCategory.id.in_(category_ids)))).all()
        known = {str(row.id) for row in rows
                 if row.tenant_id == tenant_id and bool(row.active)}
    else:
        from thor.platform.infra.service_client import catalog_client
        try:
            categories = await catalog_client.categories(tenant_id)
        except HTTPException as exc:
            _blocking_error(503, "catalog_validation_unavailable",
                            "catalog binding validation is unavailable",
                            dependency="catalog", upstream_status=exc.status_code)
        known = {str(category.get("id") or "") for category in categories
                 if category.get("active", True)}
    unknown = sorted(category_ids - known)
    if unknown:
        _blocking_error(422, "cross_tenant_binding",
                        "collection category is missing or outside this storefront tenant",
                        path="modules[].config.category_id", ids=unknown)


async def _validate_release_boundary(db, *, page: ErpWebsitePage,
                                     schema_version: int, template: str,
                                     modules: list, context: str,
                                     catalog_db=None) -> list[dict]:
    normalized = validate_layout(schema_version=schema_version, template=template,
                                 modules=modules, context=context)
    await _validate_site_market_config(db, page=page)
    await _validate_catalog_bindings(tenant_id=page.tenant_id, modules=normalized,
                                     catalog_db=catalog_db)
    return normalized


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


async def _find_idempotent_schedule(db, *, tenant_id: str, page_id: str,
                                    release_revision: int | None,
                                    draft_revision: int | None,
                                    expected_published_revision: int,
                                    publish_at: datetime,
                                    restore_at: datetime | None,
                                    restore_release_revision: int | None):
    """Find a retry of the same schedule request without adding a new release."""
    query = select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id,
        ErpStorefrontPublicationSchedule.expected_published_revision == expected_published_revision,
        ErpStorefrontPublicationSchedule.publish_at == publish_at,
        ErpStorefrontPublicationSchedule.status.in_(("scheduled", "executed", "conflict")))
    if release_revision is not None:
        query = query.where(ErpStorefrontPublicationSchedule.release_revision == release_revision)
    rows = (await db.scalars(query.order_by(
        ErpStorefrontPublicationSchedule.created_at,
        ErpStorefrontPublicationSchedule.id))).all()
    for row in rows:
        if draft_revision is not None:
            target = await db.scalar(select(ErpStorefrontPageRelease).where(
                ErpStorefrontPageRelease.tenant_id == tenant_id,
                ErpStorefrontPageRelease.page_id == page_id,
                ErpStorefrontPageRelease.release_revision == row.release_revision))
            if (target is None or target.kind != "scheduled"
                    or target.source_draft_revision != draft_revision):
                continue
        child = await db.scalar(select(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
            ErpStorefrontPublicationSchedule.page_id == page_id,
            ErpStorefrontPublicationSchedule.parent_schedule_id == row.id))
        has_restore = restore_at is not None or restore_release_revision is not None
        if not has_restore and child is None:
            return row, None
        if (has_restore and child is not None
                and child.publish_at == restore_at
                and child.release_revision == restore_release_revision
                and child.expected_published_revision == row.release_revision):
            return row, child
    return None, None


def _schedule_operation_key(*, tenant_id: str, page_id: str,
                            target_release_revision: int,
                            expected_published_revision: int,
                            publish_at: datetime,
                            restore_at: datetime | None = None,
                            restore_release_revision: int | None = None,
                            role: str = "publish",
                            parent_operation_key: str | None = None) -> str:
    """Return a stable identity for one publication intent."""
    payload = {
        "schema": 1,
        "role": role,
        "tenant_id": tenant_id,
        "page_id": page_id,
        "target_release_revision": target_release_revision,
        "expected_published_revision": expected_published_revision,
        "publish_at": publish_at.isoformat(),
        "restore_at": restore_at.isoformat() if restore_at else None,
        "restore_release_revision": restore_release_revision,
        "parent_operation_key": parent_operation_key,
    }
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _schedule_by_operation_key(db, operation_key: str):
    return await db.scalar(select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.operation_key == operation_key))


async def _insert_schedule(db, *, operation_key: str, **values):
    """Insert behind the database idempotency gate and safely converge races."""
    row = ErpStorefrontPublicationSchedule(operation_key=operation_key, **values)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        existing = await _schedule_by_operation_key(db, operation_key)
        if existing is None:
            _blocking_error(409, "schedule_idempotency_conflict",
                            "publication schedule operation key is already claimed")
        return existing
    return row


async def published_page_snapshot(db, *, tenant_id: str, site_id: str,
                                 slug: str) -> tuple[ErpWebsitePage, ErpStorefrontPageRelease | None] | None:
    """Read the published pointer and its immutable release in one snapshot.

    PostgreSQL gives one statement one MVCC snapshot, so a buyer observes a
    complete old or new release while publish/restore commits the page pointer
    and release row together.  A broken pointer is an outage, never permission
    to fall back to legacy draft content.
    """
    release = ErpStorefrontPageRelease
    page = ErpWebsitePage
    row = (await db.execute(select(page, release).outerjoin(
        release, and_(release.tenant_id == page.tenant_id,
                      release.page_id == page.id,
                      release.release_revision == page.storefront_published_revision)
    ).where(page.tenant_id == tenant_id, page.site_id == site_id,
            page.slug == slug, page.status == "published"))).one_or_none()
    if row is None:
        return None
    page_row, release_row = row
    if int(page_row.storefront_published_revision or 0) and release_row is None:
        raise HTTPException(503, "published storefront release unavailable")
    if release_row is None and int(page_row.storefront_published_revision or 0):
        raise HTTPException(503, "published storefront release unavailable")
    return page_row, release_row


async def publish_draft(db, *, tenant_id: str, page_id: str, draft_revision: int,
                        expected_published_revision: int, context: str,
                        actor_id: str, catalog_db=None) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    if int(page.storefront_published_revision or 0) != expected_published_revision:
        _conflict(page, "published storefront revision changed")
    draft = await db.scalar(select(ErpStorefrontPageDraft).where(
        ErpStorefrontPageDraft.tenant_id == tenant_id,
        ErpStorefrontPageDraft.page_id == page_id).with_for_update())
    if draft is None or draft.revision != draft_revision:
        _conflict(page, "draft storefront revision changed")
    # Revalidate every dependency at the release boundary before creating any
    # release or changing the published pointer.
    normalized = await _validate_release_boundary(
        db, page=page, schema_version=draft.schema_version, template=draft.template,
        modules=draft.modules or [], context=context, catalog_db=catalog_db)
    draft.modules = normalized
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


async def release_diff(db, *, tenant_id: str, page_id: str,
                       release_revision: int, base_release_revision: int | None = None) -> dict:
    """Compare two immutable releases within exactly one tenant-owned page."""
    await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    target = await db.scalar(select(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.tenant_id == tenant_id,
        ErpStorefrontPageRelease.page_id == page_id,
        ErpStorefrontPageRelease.release_revision == release_revision))
    if target is None:
        raise HTTPException(404, "storefront release not found")
    if base_release_revision is not None:
        if base_release_revision == release_revision:
            raise HTTPException(422, "base release must differ from target release")
        base = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == base_release_revision))
        if base is None:
            raise HTTPException(404, "base storefront release not found")
    else:
        base = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision < release_revision).order_by(
            ErpStorefrontPageRelease.release_revision.desc()).limit(1))
    base_dto = release_dto(base) if base else {"revision": 0, "template": None, "modules": []}
    target_dto = release_dto(target)
    return {"base_release": base_dto, "release": target_dto,
            **summarize_release_diff(base_dto, target_dto)}


async def list_publication_log(db, *, tenant_id: str, page_id: str,
                               offset: int = 0, limit: int = 100) -> dict:
    """Timeline of persisted publication facts, including actual user actors."""
    await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    releases = (await db.scalars(select(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.tenant_id == tenant_id,
        ErpStorefrontPageRelease.page_id == page_id))).all()
    schedules = (await db.scalars(select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id))).all()
    events: list[dict] = []
    for release in releases:
        events.append({"event_type": "release_created", "occurred_at": release.created_at.isoformat() if release.created_at else None,
                       "actor_id": release.published_by, "actor_type": "user",
                       "release_revision": release.release_revision, "release_kind": release.kind,
                       "message": "%s版本 %s" % ("恢复" if release.kind == "restore" else "创建发布", release.release_revision)})
    for schedule in schedules:
        events.append({"event_type": "schedule_created", "occurred_at": schedule.created_at.isoformat() if schedule.created_at else None,
                       "actor_id": schedule.created_by, "actor_type": "user",
                       "schedule_id": schedule.id, "release_revision": schedule.release_revision,
                       "message": "创建版本 %s 的发布排期" % schedule.release_revision})
        if schedule.cancelled_at:
            events.append({"event_type": "schedule_cancelled", "occurred_at": schedule.cancelled_at.isoformat(),
                           "actor_id": schedule.cancelled_by, "actor_type": "user",
                           "schedule_id": schedule.id, "release_revision": schedule.release_revision,
                           "message": "取消版本 %s 的发布排期" % schedule.release_revision})
        elif schedule.executed_at:
            events.append({"event_type": "schedule_executed" if schedule.status == "executed" else "schedule_conflict",
                           "occurred_at": schedule.executed_at.isoformat(), "actor_id": None,
                           "actor_type": "system", "schedule_id": schedule.id,
                           "release_revision": schedule.release_revision,
                           "message": "系统已发布版本 %s" % schedule.release_revision if schedule.status == "executed" else (schedule.conflict_reason or "排期未执行")})
    events.sort(key=lambda event: event["occurred_at"] or "", reverse=True)
    offset, limit = max(offset, 0), min(max(limit, 1), 100)
    return {"events": events[offset:offset + limit], "offset": offset, "limit": limit,
            "total": len(events)}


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
                           restore_release_revision: int | None = None,
                           catalog_db=None) -> dict:
    page = await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    if int(page.storefront_published_revision or 0) != expected_published_revision:
        _conflict(page, "published storefront revision changed")
    await _validate_site_market_config(db, page=page)
    release = None
    draft = None
    normalized = None
    if draft_revision is not None:
        draft = await db.scalar(select(ErpStorefrontPageDraft).where(
            ErpStorefrontPageDraft.tenant_id == tenant_id,
            ErpStorefrontPageDraft.page_id == page_id).with_for_update())
        if draft is None or draft.revision != draft_revision:
            _conflict(page, "draft storefront revision changed")
        normalized = await _validate_release_boundary(
            db, page=page, schema_version=draft.schema_version, template=draft.template,
            modules=draft.modules or [], context=context, catalog_db=catalog_db)
    else:
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == release_revision))
    if release is None:
        if normalized is None:
            raise HTTPException(404, "storefront release not found")
    else:
        await _validate_release_boundary(
            db, page=page, schema_version=release.schema_version, template=release.template,
            modules=release.modules or [], context=context, catalog_db=catalog_db)
    if publish_at <= _utcnow():
        _blocking_error(422, "invalid_schedule_time", "publish_at must be in the future",
                        path="publish_at")
    restore = None
    if restore_at is not None or restore_release_revision is not None:
        if restore_at is None or restore_release_revision is None or restore_at <= publish_at:
            _blocking_error(422, "invalid_restore_schedule",
                            "restore_at must follow publish_at with a restore_release_revision",
                            path="restore_at")
        restore = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == tenant_id,
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == restore_release_revision))
        if restore is None:
            raise HTTPException(404, "restore storefront release not found")
        await _validate_release_boundary(
            db, page=page, schema_version=restore.schema_version, template=restore.template,
            modules=restore.modules or [], context=context, catalog_db=catalog_db)
    # Check the legacy semantic identity before deriving the next release
    # revision. A prior draft schedule has already advanced the counter, but a
    # retry must still resolve to that original immutable target revision.
    existing_schedule, existing_restore_schedule = await _find_idempotent_schedule(
        db, tenant_id=tenant_id, page_id=page_id, release_revision=release_revision,
        draft_revision=draft_revision,
        expected_published_revision=expected_published_revision, publish_at=publish_at,
        restore_at=restore_at, restore_release_revision=restore_release_revision)
    if existing_schedule is not None:
        return _schedule_result(existing_schedule, existing_restore_schedule)
    target_release_revision = (release.release_revision if release is not None else
                               int(page.storefront_release_counter or 0) + 1)
    operation_key = _schedule_operation_key(
        tenant_id=tenant_id, page_id=page_id,
        target_release_revision=target_release_revision,
        expected_published_revision=expected_published_revision,
        publish_at=publish_at, restore_at=restore_at,
        restore_release_revision=restore_release_revision)
    restore_operation_key = None
    if restore is not None:
        restore_operation_key = _schedule_operation_key(
            tenant_id=tenant_id, page_id=page_id,
            target_release_revision=restore_release_revision,
            expected_published_revision=target_release_revision,
            publish_at=restore_at, role="restore",
            parent_operation_key=operation_key)
    existing_schedule = await _schedule_by_operation_key(db, operation_key)
    if existing_schedule is not None:
        existing_restore = (await _schedule_by_operation_key(db, restore_operation_key)
                            if restore_operation_key else None)
        return _schedule_result(existing_schedule, existing_restore)
    if release is None:
        draft.modules = normalized
        release = await _release_from_draft(db, page=page, draft=draft,
                                            actor_id=actor_id, kind="scheduled")
    schedule = await _insert_schedule(
        db, operation_key=operation_key, tenant_id=tenant_id, page_id=page_id,
        release_revision=release.release_revision,
        expected_published_revision=expected_published_revision, publish_at=publish_at,
        created_by=actor_id)
    result = _schedule_result(schedule)
    if restore is not None:
        end_schedule = await _insert_schedule(
            db, operation_key=restore_operation_key, tenant_id=tenant_id, page_id=page_id,
            release_revision=restore_release_revision,
            expected_published_revision=release.release_revision, publish_at=restore_at,
            created_by=actor_id, parent_schedule_id=schedule.id)
        result = _schedule_result(schedule, end_schedule)
    return result


SCHEDULE_STATUSES = frozenset({"scheduled", "executed", "conflict", "cancelled"})


def _schedule_result(row, restore_row=None) -> dict:
    result = {"schedule_id": row.id, "release_revision": row.release_revision,
              "expected_published_revision": row.expected_published_revision,
              "publish_at": row.publish_at.isoformat(), "status": row.status}
    if restore_row is not None:
        result["restore_schedule_id"] = restore_row.id
    return result


def _schedule_dto(row, *, linked_children=()) -> dict:
    def stamp(value):
        return value.isoformat() + "Z" if value else None

    return {"schedule_id": row.id, "page_id": row.page_id,
            "release_revision": row.release_revision,
            "expected_published_revision": row.expected_published_revision,
            "publish_at": stamp(row.publish_at), "status": row.status,
            "created_by": row.created_by, "created_at": stamp(row.created_at),
            "executed_at": stamp(row.executed_at), "conflict_reason": row.conflict_reason,
            "cancelled_by": row.cancelled_by, "cancelled_at": stamp(row.cancelled_at),
            "parent_schedule_id": row.parent_schedule_id,
            "restore_schedule_ids": list(linked_children),
            # A standalone legacy row cannot safely be distinguished from a
            # pre-0196 unlinked restore; never infer links from revisions.
            "relationship": ("restore" if row.parent_schedule_id else
                             "publication_with_restore" if linked_children else "unlinked"),
            "relationship_note": (None if row.parent_schedule_id or linked_children else
                                  "Standalone or legacy unlinked task; no restoration inferred"),
            "can_cancel": row.status == "scheduled",
            "status_reason": {"scheduled": "Waiting for scheduled time and published revision check",
                              "executed": "Published pointer switched; later publications may supersede it",
                              "conflict": row.conflict_reason,
                              "cancelled": "Cancelled without changing the published page"}.get(row.status, row.status)}


async def list_schedules(db, *, tenant_id: str, page_id: str, offset: int = 0,
                         limit: int = 50, status: str = "") -> dict:
    if status and status not in SCHEDULE_STATUSES:
        raise HTTPException(422, "invalid schedule status")
    page = await db.scalar(select(ErpWebsitePage.id).where(
        ErpWebsitePage.id == page_id, ErpWebsitePage.tenant_id == tenant_id))
    if page is None:
        raise HTTPException(404, "storefront page not found")
    offset, limit = max(offset, 0), min(max(limit, 1), 100)
    scoped = select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id)
    if status:
        scoped = scoped.where(ErpStorefrontPublicationSchedule.status == status)
    total = await db.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = (await db.scalars(scoped.order_by(
        ErpStorefrontPublicationSchedule.publish_at.desc(),
        ErpStorefrontPublicationSchedule.id.desc()).offset(offset).limit(limit))).all()
    children = {}
    if rows:
        links = await db.execute(select(ErpStorefrontPublicationSchedule.parent_schedule_id,
                                        ErpStorefrontPublicationSchedule.id).where(
            ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
            ErpStorefrontPublicationSchedule.page_id == page_id,
            ErpStorefrontPublicationSchedule.parent_schedule_id.in_([row.id for row in rows])))
        for parent, child in links:
            children.setdefault(parent, []).append(child)
    return {"schedules": [_schedule_dto(row, linked_children=children.get(row.id, ())) for row in rows],
            "offset": offset, "limit": limit, "total": int(total or 0)}


async def cancel_schedule(db, *, tenant_id: str, page_id: str,
                           schedule_id: str, actor_id: str) -> dict:
    # All mutation paths acquire page before schedule; a worker never holds
    # a schedule lock while waiting for a canceller's page lock.
    await _locked_page(db, tenant_id=tenant_id, page_id=page_id)
    row = await db.scalar(select(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id,
        ErpStorefrontPublicationSchedule.id == schedule_id).with_for_update()
        .execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "storefront schedule not found")
    if row.status != "scheduled":
        raise HTTPException(409, detail={"message": "schedule is no longer queued",
                                         "schedule_id": row.id, "status": row.status})
    at = _utcnow()
    changed = await db.execute(update(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.id == schedule_id,
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id,
        ErpStorefrontPublicationSchedule.status == "scheduled").values(
            status="cancelled", cancelled_at=at, cancelled_by=actor_id))
    if changed.rowcount != 1:
        raise HTTPException(409, "schedule changed concurrently")
    children = (await db.execute(update(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.parent_schedule_id == schedule_id,
        ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
        ErpStorefrontPublicationSchedule.page_id == page_id,
        ErpStorefrontPublicationSchedule.status == "scheduled").values(
            status="cancelled", cancelled_at=at, cancelled_by=actor_id)
        .returning(ErpStorefrontPublicationSchedule.id))).scalars().all()
    await db.flush()
    return {"schedule_id": schedule_id, "status": "cancelled",
            "cancelled_schedule_ids": [schedule_id, *children],
            "cancelled_by": actor_id, "cancelled_at": at.isoformat() + "Z",
            "published_unchanged": True}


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
    candidates = (await db.execute(select(ErpStorefrontPublicationSchedule.id,
                                         ErpStorefrontPublicationSchedule.tenant_id,
                                         ErpStorefrontPublicationSchedule.page_id).where(
        ErpStorefrontPublicationSchedule.status == "scheduled",
        ErpStorefrontPublicationSchedule.publish_at <= now).order_by(
        ErpStorefrontPublicationSchedule.publish_at).limit(min(max(limit, 1), 500)))).all()
    executed = conflicted = 0
    for schedule_id, tenant_id, page_id in candidates:
        page = await db.scalar(select(ErpWebsitePage).where(
            ErpWebsitePage.id == page_id, ErpWebsitePage.tenant_id == tenant_id)
            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if page is None:
            continue
        schedule = await db.scalar(select(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.id == schedule_id,
            ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
            ErpStorefrontPublicationSchedule.page_id == page_id).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True))
        if schedule is None or schedule.status != "scheduled":
            await db.commit()
            continue
        # Conditional write also serializes with cancellation on SQLite,
        # where SELECT FOR UPDATE is not implemented.  A losing tick cannot
        # turn a committed cancellation back into an executed task.
        claimed = await db.execute(update(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.id == schedule_id,
            ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
            ErpStorefrontPublicationSchedule.page_id == page_id,
            ErpStorefrontPublicationSchedule.status == "scheduled").values(status="scheduled"))
        if claimed.rowcount != 1:
            await db.commit()
            continue
        await db.refresh(page)
        if schedule.parent_schedule_id:
            parent = await db.scalar(select(ErpStorefrontPublicationSchedule).where(
                ErpStorefrontPublicationSchedule.id == schedule.parent_schedule_id,
                ErpStorefrontPublicationSchedule.tenant_id == tenant_id,
                ErpStorefrontPublicationSchedule.page_id == page_id))
            if parent is None or parent.status != "executed":
                schedule.status = "conflict"
                schedule.conflict_reason = "linked publication did not execute"
                schedule.executed_at = now
                conflicted += 1
                await db.commit()
                continue
        if int(page.storefront_published_revision or 0) != schedule.expected_published_revision:
            schedule.status = "conflict"
            schedule.conflict_reason = "published revision changed after scheduling"
            schedule.executed_at = now
            conflicted += 1
            await db.commit()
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
            await db.commit()
            continue
        page.storefront_published_revision = release.release_revision
        page.status = "published"
        page.published_at = now
        schedule.status = "executed"
        schedule.executed_at = now
        executed += 1
        await db.commit()
    return {"scanned": len(candidates), "executed": executed, "conflicted": conflicted}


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
