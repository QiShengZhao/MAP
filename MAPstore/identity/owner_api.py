"""Commerce-internal owner facts; no caller token/identity overrides."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from MAPstore.core.service_credentials import require_commerce_internal_token
from MAPstore.identity import models
from MAPstore.identity.dto import (ErpIdentityDTO, MemberFactsDTO,
                                  PlatformTenantDTO, TenantBriefDTO, UserBriefDTO)


def user_brief(user, user_id: str) -> dict:
    return dict(id=user_id, email=(user.email or "") if user else "",
                display_name=(user.display_name or "") if user else "",
                is_commerce_admin=bool(user and user.is_commerce_admin),
                exists=user is not None, disabled=bool(user and user.disabled_at is not None))


def tenant_brief(tenant, tenant_id: str) -> dict:
    return dict(id=tenant_id, name=tenant.name if tenant else "",
                slug=tenant.slug if tenant else "",
                commerce_kind=tenant.commerce_kind if tenant else "", exists=tenant is not None)


async def _require_internal(request: Request) -> None:
    if (len(request.headers.getlist("x-internal-token")) > 1
            or "x-service-identity" in request.headers):
        raise HTTPException(403, "ambiguous identity owner credentials")
    require_commerce_internal_token(request.headers.get("x-internal-token", ""))


def register_owner_routes(app, *, session_factory, account_scope, erp_profile):
    router = APIRouter(prefix="/internal/identity", dependencies=[Depends(_require_internal)],
                       include_in_schema=False)

    @router.get("/tenant", response_model=PlatformTenantDTO)
    async def platform_tenant(request: Request):
        factory = await session_factory(request)
        async with factory() as db:
            tenant = await db.scalar(select(models.Tenant).where(models.Tenant.slug == "platform"))
            if tenant is None or tenant.commerce_kind != "self_operated":
                raise HTTPException(503, "Commerce platform tenant is unavailable")
            return {"tenant_id": tenant.id}

    @router.get("/tenants/{tenant_id}", response_model=TenantBriefDTO)
    async def get_tenant(tenant_id: str, request: Request):
        factory = await session_factory(request)
        async with factory() as db:
            return tenant_brief(await db.get(models.Tenant, tenant_id), tenant_id)

    @router.get("/users/{user_id}", response_model=UserBriefDTO)
    async def get_user(user_id: str, request: Request):
        factory = await session_factory(request)
        async with factory() as db:
            return user_brief(await db.get(models.User, user_id), user_id)

    @router.get("/erp-identity", response_model=ErpIdentityDTO)
    async def erp_identity(user_id: str, tenant_id: str, request: Request,
                           enforce_scope: bool = True):
        factory = await session_factory(request)
        async with factory() as db:
            user = await db.get(models.User, user_id)
            if user is None or user.disabled_at is not None:
                raise HTTPException(403, "Commerce actor is disabled or unavailable")
            member = await db.scalar(select(models.TenantMember).where(
                models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == user_id))
            if member is None or await db.get(models.Tenant, tenant_id) is None:
                raise HTTPException(403, "Commerce tenant membership is unavailable")
            kind, scoped = await account_scope(db, user)
            accessible = kind != "platform_manager" and any(item["id"] == tenant_id for item in scoped)
            if enforce_scope and kind != "platform_manager" and not accessible:
                raise HTTPException(403, "tenant is outside current Commerce scope")
            facts = erp_profile(user, tenant_id, member.role, kind, scoped)
            facts.update(store_access=accessible, is_commerce_admin=bool(user.is_commerce_admin), actor_kind="user")
            return facts

    @router.get("/tenants/{tenant_id}/members/{user_id}", response_model=MemberFactsDTO)
    async def member_facts(tenant_id: str, user_id: str, request: Request):
        factory = await session_factory(request)
        async with factory() as db:
            tenant = await db.get(models.Tenant, tenant_id)
            user = await db.get(models.User, user_id)
            member = await db.scalar(select(models.TenantMember).where(
                models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == user_id))
            exists = tenant is not None and user is not None and member is not None
            return dict(id=member.id if exists else "", tenant_id=tenant_id, user_id=user_id,
                        role=member.role if exists else "", commerce_kind=tenant.commerce_kind if tenant else "",
                        exists=exists, disabled=bool(user and user.disabled_at is not None),
                        is_commerce_admin=bool(user and user.is_commerce_admin))

    app.include_router(router)
