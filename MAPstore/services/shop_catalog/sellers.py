"""Seller state transitions executed only in Catalog's owner transaction."""
from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
from MAPstore.core.db_base import now


def shop_dto(row: SellerShop | None, *, tenant_id: str = "", slug: str = "") -> dict:
    if row is None:
        return {"exists": False, "id": "", "tenant_id": tenant_id,
                "store_slug": slug, "status": ""}
    return {"exists": True, "id": row.id, "tenant_id": row.tenant_id,
            "store_name": row.store_name, "store_slug": row.store_slug,
            "store_logo": row.store_logo, "description": row.description,
            "store_names": row.names or {}, "names": row.names or {},
            "status": row.status, "commission_rate_bps": row.commission_rate_bps,
            "contact_email": row.contact_email,
            "commerce_kind": row.commerce_kind, "version": row.version,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat()}


def _validate_actor(actor_id: str, actor_kind: str = "user") -> None:
    if not actor_id or len(actor_id) > 128:
        raise HTTPException(403, "authenticated shop actor required")
    if actor_kind not in {"user", "service"}:
        raise HTTPException(403, "unsupported shop actor")


def _event(db, row, action: str, actor_id: str, before: dict, *,
           actor_kind: str = "user", request_id: str = "") -> None:
    _validate_actor(actor_id, actor_kind)
    db.add(SellerShopEvent(tenant_id=row.tenant_id, shop_id=row.id,
        actor_id=actor_id, actor_kind=actor_kind, action=action,
        before=before, after=shop_dto(row), request_id=request_id[:128]))


async def shop_by_tenant(db, tenant_id: str, *, lock: bool = False) -> SellerShop | None:
    query = select(SellerShop).where(SellerShop.tenant_id == tenant_id)
    return await db.scalar(query.with_for_update() if lock else query)


async def apply_shop(db, *, tenant_id: str, actor_id: str, store_name: str,
                     store_slug: str, store_logo: str = "", description: str = "",
                     contact_email: str = "", names: dict | None = None,
                     actor_kind: str = "user", request_id: str = "", identity=None) -> dict:
    _validate_actor(actor_id, actor_kind)
    if identity is None:
        from MAPstore.runtime.identity_client import commerce_identity_owner_client
        identity = commerce_identity_owner_client
    tenant = await identity.tenant_brief(tenant_id)
    if not tenant.get("exists"):
        raise HTTPException(404, "Commerce tenant not found")
    if tenant.get("commerce_kind") != "merchant":
        raise HTTPException(409, "self-operated stores do not use merchant applications")
    actor = await identity.erp_identity(actor_id, tenant_id)
    if actor.get("role") not in {"owner", "admin"} or not actor.get("store_access"):
        raise HTTPException(403, "Commerce store operator required")
    slug = store_slug.strip().lower()
    if slug in {"platform", "self"} or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}[a-z0-9]", slug):
        raise HTTPException(422, "invalid or reserved store slug")
    if not 2 <= len(store_name.strip()) <= 128:
        raise HTTPException(422, "store name must be 2-128 characters")
    row = await shop_by_tenant(db, tenant_id, lock=True)
    if row and row.status not in {"apply", "rejected"}:
        raise HTTPException(409, f"shop already {row.status}")
    other = await db.scalar(select(SellerShop.id).where(
        SellerShop.store_slug == slug, SellerShop.tenant_id != tenant_id))
    if other:
        raise HTTPException(409, "store slug already taken")
    before = shop_dto(row)
    if row is None:
        row = SellerShop(tenant_id=tenant_id, store_name=store_name.strip(), store_slug=slug)
        db.add(row)
        await db.flush()
    else:
        row.version += 1
    row.store_name, row.store_slug = store_name.strip(), slug
    row.store_logo, row.description = store_logo, description
    row.contact_email, row.names = contact_email, names or {}
    row.status, row.updated_at = "apply", now()
    _event(db, row, "shop.apply", actor_id, before,
           actor_kind=actor_kind, request_id=request_id)
    return {**shop_dto(row), "shop_id": row.id, "ok": True}


async def ensure_self_shop(db, *, tenant_id: str = "", identity=None,
                           actor_id: str = "commerce:catalog", actor_kind: str = "service",
                           request_id: str = "") -> dict:
    _validate_actor(actor_id, actor_kind)
    if identity is None:
        from MAPstore.runtime.identity_client import commerce_identity_owner_client
        identity = commerce_identity_owner_client
    canonical_id = await identity.platform_tenant_id()
    tenant_id = tenant_id or canonical_id
    tenant = await identity.tenant_brief(tenant_id)
    if not tenant.get("exists") or tenant.get("commerce_kind") != "self_operated":
        raise HTTPException(409, "Commerce self-operated tenant required")
    row = await shop_by_tenant(db, tenant_id, lock=True)
    if row:
        if row.commerce_kind != "self_operated" or row.commission_rate_bps != 0:
            raise HTTPException(409, "canonical Commerce self-store conflict")
        return shop_dto(row)
    slug = "platform" if tenant_id == canonical_id else tenant.get("slug", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}[a-z0-9]", slug):
        raise HTTPException(409, "invalid Commerce self-store slug")
    row = SellerShop(tenant_id=tenant_id, store_name=tenant.get("name") or "Self-operated",
        store_slug=slug, status="active", commerce_kind="self_operated",
        commission_rate_bps=0)
    db.add(row)
    await db.flush()
    _event(db, row, "shop.self.created", actor_id, {}, actor_kind=actor_kind, request_id=request_id)
    return shop_dto(row)


async def moderate_shop(db, tenant_id: str, action: str, *, actor_id: str,
                        expected_version: int | None = None, request_id: str = "") -> dict:
    _validate_actor(actor_id)
    row = await shop_by_tenant(db, tenant_id, lock=True)
    if row is None:
        raise HTTPException(404, "shop not found")
    if row.commerce_kind == "self_operated":
        raise HTTPException(409, "canonical self-store cannot be moderated")
    if expected_version is not None and row.version != expected_version:
        raise HTTPException(409, "shop version is stale")
    transitions = {"approve": ({"apply", "approved"}, "active"),
                   "reject": ({"apply", "approved"}, "rejected"),
                   "suspend": ({"active"}, "suspended"),
                   "resume": ({"suspended"}, "active")}
    allowed, target = transitions.get(action, (set(), ""))
    if row.status not in allowed:
        raise HTTPException(409, "invalid shop state transition")
    before = shop_dto(row)
    row.status, row.version, row.updated_at = target, row.version + 1, now()
    _event(db, row, f"shop.{action}", actor_id, before, request_id=request_id)
    return {**shop_dto(row), "ok": True}


async def update_shop(db, tenant_id: str, patch: dict, *, actor_id: str,
                      expected_version: int | None = None, request_id: str = "") -> dict:
    _validate_actor(actor_id)
    row = await shop_by_tenant(db, tenant_id, lock=True)
    if row is None:
        raise HTTPException(404, "shop not found")
    if expected_version is not None and row.version != expected_version:
        raise HTTPException(409, "shop version is stale")
    if set(patch) - {"commission_rate_bps", "store_name", "store_logo", "description", "names"}:
        raise HTTPException(422, "unsupported shop patch")
    if "commission_rate_bps" in patch:
        rate = patch["commission_rate_bps"]
        if type(rate) is not int or not 0 <= rate <= 10000:
            raise HTTPException(422, "commission must be 0-10000 basis points")
        if row.commerce_kind == "self_operated" and rate:
            raise HTTPException(409, "self-store commission must be zero")
    before = shop_dto(row)
    for key, value in patch.items():
        setattr(row, key, value)
    row.version, row.updated_at = row.version + 1, now()
    _event(db, row, "shop.update", actor_id, before, request_id=request_id)
    return {**shop_dto(row), "ok": True}
