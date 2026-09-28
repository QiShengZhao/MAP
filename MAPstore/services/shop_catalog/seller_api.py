"""Commerce Catalog storefront owner endpoints and manager moderation."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.core.service_credentials import require_commerce_internal_token
from MAPstore.runtime.identity_client import resolve_commerce_identity
from MAPstore.services.shop_catalog import sellers


router = APIRouter(prefix="/internal/catalog/shops", tags=["internal-seller-authority"])
admin_router = APIRouter(prefix="/internal/platform-admin/shops", tags=["commerce-shop-admin"])
get_db = get_db_for(CATALOG)


def verify_internal(request: Request, x_internal_token: str = Header(...)) -> None:
    if (len(request.headers.getlist("x-internal-token")) != 1
            or request.headers.getlist("x-service-identity")):
        raise HTTPException(403, "ambiguous Commerce service credential")
    require_commerce_internal_token(x_internal_token)
    request.state.commerce_service_context = True


async def manager(request: Request, _service=Depends(verify_internal)) -> dict:
    if len(request.headers.getlist("authorization")) != 1:
        raise HTTPException(401, "one Commerce manager token required")
    raw = request.headers.get("authorization", "")
    if not raw.startswith("Bearer ") or not raw[7:].strip():
        raise HTTPException(401, "Commerce manager token required")
    identity = await resolve_commerce_identity(raw[7:].strip(),
        client=getattr(request.app.state, "commerce_identity_http_client", None))
    if (identity["commerce_admin"] is not True or identity["account_type"] != "platform_manager"
            or identity.get("actor_kind") != "user" or identity.get("store_access") is not False):
        raise HTTPException(403, "Commerce manager required")
    return identity


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=36)
    actor_id: str = Field(min_length=1, max_length=36)
    actor_kind: str = Field(default="user", pattern="^user$")
    store_name: str = Field(min_length=2, max_length=128)
    store_slug: str = Field(min_length=3, max_length=64)
    store_logo: str = Field(default="", max_length=512)
    description: str = Field(default="", max_length=2000)
    contact_email: str = Field(default="", max_length=255)
    names: dict[str, str] = Field(default_factory=dict)


class ModerationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, gt=0)


class PatchIn(ModerationIn):
    commission_rate_bps: StrictInt | None = Field(default=None, ge=0, le=10000)
    store_name: str | None = Field(default=None, min_length=2, max_length=128)
    store_logo: str | None = Field(default=None, max_length=512)
    description: str | None = Field(default=None, max_length=2000)
    names: dict[str, str] | None = None


class SelfShopIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=36)


@router.get("", dependencies=[Depends(verify_internal)])
async def active_shops(db=Depends(get_db)):
    return [sellers.shop_dto(row) for row in (await db.scalars(select(SellerShop)
        .where(SellerShop.status == "active").order_by(SellerShop.store_slug))).all()]


@router.get("/by-tenant/{tenant_id}", dependencies=[Depends(verify_internal)])
async def by_tenant(tenant_id: str, db=Depends(get_db)):
    return sellers.shop_dto(await sellers.shop_by_tenant(db, tenant_id), tenant_id=tenant_id)


@router.get("/by-slug/{slug}", dependencies=[Depends(verify_internal)])
async def by_slug(slug: str, db=Depends(get_db)):
    return sellers.shop_dto(await db.scalar(select(SellerShop).where(
        SellerShop.store_slug == slug)), slug=slug)


@router.post("/ensure-self", dependencies=[Depends(verify_internal)])
async def ensure_self(req: SelfShopIn | None = None, db=Depends(get_db)):
    try:
        result = await sellers.ensure_self_shop(db, tenant_id=req.tenant_id if req else "")
        await db.commit()
        return result
    except IntegrityError:
        await db.rollback()
        # A concurrent creation may win; re-read without mutating it.
        from MAPstore.runtime.identity_client import commerce_identity_owner_client
        tid = req.tenant_id if req else await commerce_identity_owner_client.platform_tenant_id()
        row = await sellers.shop_by_tenant(db, tid)
        if row and row.commerce_kind == "self_operated" and not row.commission_rate_bps:
            return sellers.shop_dto(row)
        raise HTTPException(409, "Commerce self-store uniqueness conflict") from None


@router.post("/apply", dependencies=[Depends(verify_internal)])
async def apply(req: ApplyIn, request: Request, db=Depends(get_db)):
    try:
        result = await sellers.apply_shop(db, **req.model_dump(),
                                          request_id=request.headers.get("x-request-id", ""))
        await db.commit()
        return result
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "shop identity already exists") from exc


@admin_router.get("")
async def list_shops(status: str = "", tenant_id: str = "",
                      page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                      keyword: str = Query("", max_length=128),
                      _manager=Depends(manager), db=Depends(get_db)):
    stmt = select(SellerShop)
    if status:
        stmt = stmt.where(SellerShop.status == status)
    if tenant_id:
        stmt = stmt.where(SellerShop.tenant_id == tenant_id)
    if keyword:
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(or_(SellerShop.store_name.ilike(f"%{escaped}%", escape="\\"),
                              SellerShop.store_slug.ilike(f"%{escaped}%", escape="\\")))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    return {"total": total or 0, "page": page, "page_size": page_size,
            "shops": [sellers.shop_dto(row) for row in (await db.scalars(
        stmt.order_by(SellerShop.created_at.desc(), SellerShop.id.desc())
        .offset((page - 1) * page_size).limit(page_size))).all()]}


@admin_router.get("/audit")
async def shop_audit(tenant_id: str = "", limit: int = Query(200, ge=1, le=500),
                      _manager=Depends(manager), db=Depends(get_db)):
    stmt = select(SellerShopEvent)
    if tenant_id:
        stmt = stmt.where(SellerShopEvent.tenant_id == tenant_id)
    return {"events": [{"id": event.id, "tenant_id": event.tenant_id,
        "actor_id": event.actor_id, "actor_kind": event.actor_kind,
        "action": event.action, "entity_type": "seller_shop", "entity_id": event.shop_id,
        "before": event.before, "after": event.after, "request_id": event.request_id,
        "created_at": event.created_at.isoformat()} for event in (await db.scalars(
            stmt.order_by(SellerShopEvent.created_at.desc()).limit(limit))).all()]}


@admin_router.post("/{tenant_id}/{action}")
async def moderate(tenant_id: str, action: str, request: Request,
                   req: ModerationIn | None = None,
                   actor=Depends(manager), db=Depends(get_db)):
    if action == "ensure-self":
        try:
            result = await sellers.ensure_self_shop(db, tenant_id=tenant_id,
                actor_id=actor["user_id"], actor_kind="user", request_id=request.headers.get("x-request-id", ""))
            await db.commit()
        except IntegrityError:
            await db.rollback()
            # A concurrent ensure may already have committed this exact tenant.
            # Never turn a different tenant's slug collision into success.
            row = await sellers.shop_by_tenant(db, tenant_id)
            if row and row.commerce_kind == "self_operated" and not row.commission_rate_bps:
                result = sellers.shop_dto(row)
            else:
                raise HTTPException(409, "Commerce self-store uniqueness conflict") from None
    else:
        result = await sellers.moderate_shop(db, tenant_id, action,
            actor_id=actor["user_id"], expected_version=req.expected_version if req else None,
            request_id=request.headers.get("x-request-id", ""))
        await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return result


@admin_router.put("/{tenant_id}")
async def update_shop(tenant_id: str, req: PatchIn, request: Request,
                       actor=Depends(manager), db=Depends(get_db)):
    patch = req.model_dump(exclude_unset=True, exclude={"expected_version"})
    if any(value is None for value in patch.values()):
        raise HTTPException(422, "shop patch values cannot be null")
    result = await sellers.update_shop(db, tenant_id, patch, actor_id=actor["user_id"],
        expected_version=req.expected_version, request_id=request.headers.get("x-request-id", ""))
    await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return result
