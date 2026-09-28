"""Commerce identity management: human Bearer authority and atomic owner audit."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from MAPstore.identity import models
from MAPstore.identity.audit import IdentityAdminAudit
from MAPstore.identity.owner_api import tenant_brief, user_brief


class MemberGrantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = "owner"

    @field_validator("role")
    @classmethod
    def valid_role(cls, value):
        if value not in {"owner", "admin", "member"}:
            raise ValueError("role must be owner, admin or member")
        return value


class SelfOperatedStoreIn(MemberGrantIn):
    name: str = Field(min_length=2, max_length=128)
    slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    operator_user_id: str = Field(min_length=1, max_length=36)

    @field_validator("name", "operator_user_id")
    @classmethod
    def nonempty(cls, value):
        if value != value.strip() or not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("value must be nonempty without surrounding whitespace")
        return value


class CommerceAdminGrantIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    grant: bool


def register_admin_routes(app, *, session_factory, current_identity, tenant_choices):
    async def current_admin(current: dict = Depends(current_identity)):
        if not current["user"].is_commerce_admin:
            raise HTTPException(403, "Commerce administrator required")
        return current

    @asynccontextmanager
    async def transaction(request, current):
        factory = await session_factory(request)
        try:
            async with factory() as db:
                async with db.begin():
                    # Recheck and lock the actor inside the write transaction,
                    # so revocation cannot race an already authenticated write.
                    actor = await db.scalar(select(models.User).where(
                        models.User.id == current["user"].id).with_for_update())
                    member = await db.scalar(select(models.TenantMember).where(
                        models.TenantMember.user_id == current["user"].id,
                        models.TenantMember.tenant_id == current["tenant_id"]).with_for_update())
                    tenant = await db.scalar(select(models.Tenant.id).where(
                        models.Tenant.id == current["tenant_id"]).with_for_update())
                    if (actor is None or actor.disabled_at is not None or not actor.is_commerce_admin
                            or member is None or member.role != current["role"] or tenant is None):
                        raise HTTPException(403, "Commerce administrator context is unavailable")
                    yield db
        except SQLAlchemyError:
            raise HTTPException(503, "identity management transaction unavailable") from None

    async def audit(db, current, action, resource_id, details):
        entry = IdentityAdminAudit(actor_user_id=current["user"].id,
                                   actor_tenant_id=current["tenant_id"], action=action,
                                   resource_id=resource_id, details=details)
        db.add(entry)
        await db.flush()
        return entry.id

    async def operator(db, user_id):
        user = await db.scalar(select(models.User).where(models.User.id == user_id).with_for_update())
        if user is None:
            raise HTTPException(404, "operator user not found")
        if user.disabled_at is not None:
            raise HTTPException(409, "disabled accounts cannot operate stores")
        if user.is_commerce_admin:
            raise HTTPException(409, "Commerce management accounts cannot operate stores")
        return user

    async def self_tenant(db, tenant_id):
        tenant = await db.scalar(select(models.Tenant).where(models.Tenant.id == tenant_id).with_for_update())
        if tenant is None:
            raise HTTPException(404, "tenant not found")
        if tenant.commerce_kind != "self_operated":
            raise HTTPException(409, "tenant is not self_operated")
        return tenant

    router = APIRouter(prefix="/v1/platform", tags=["Commerce identity management"])

    async def tenant_list(request, current, limit, *, self_only=False):
        async with transaction(request, current) as db:
            query = select(models.Tenant).order_by(models.Tenant.created_at.desc(), models.Tenant.id).limit(limit)
            if self_only:
                query = query.where(models.Tenant.commerce_kind == "self_operated")
            tenants = (await db.scalars(query)).all()
            output = []
            for tenant in tenants:
                count = await db.scalar(select(func.count()).select_from(models.TenantMember).where(
                    models.TenantMember.tenant_id == tenant.id))
                output.append({**tenant_brief(tenant, tenant.id), "plan": tenant.plan, "members": count,
                               "created_at": tenant.created_at.isoformat()})
            return output

    @router.get("/tenants")
    async def list_tenants(request: Request, limit: int = Query(default=100, ge=1, le=500),
                           current: dict = Depends(current_admin)):
        return await tenant_list(request, current, limit)

    @router.get("/self-operated-stores")
    async def list_self_stores(request: Request, limit: int = Query(default=100, ge=1, le=500),
                               current: dict = Depends(current_admin)):
        return await tenant_list(request, current, limit, self_only=True)

    @router.post("/self-operated-stores", status_code=201)
    async def create_self_store(body: SelfOperatedStoreIn, request: Request,
                                 current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            user = await operator(db, body.operator_user_id)
            if body.slug == "platform":
                raise HTTPException(409, "reserved platform tenant slug")
            if await db.scalar(select(models.Tenant.id).where(models.Tenant.slug == body.slug)):
                raise HTTPException(409, "tenant slug already taken")
            tenant = models.Tenant(name=body.name, slug=body.slug, commerce_kind="self_operated", plan="enterprise")
            db.add(tenant)
            await db.flush()
            member = models.TenantMember(tenant_id=tenant.id, user_id=user.id, role=body.role)
            db.add(member)
            await db.flush()
            audit_id = await audit(db, current, "self_operated_store.create", tenant.id,
                                   {"operator_user_id": user.id, "member_id": member.id,
                                    "role": body.role, "commerce_kind": "self_operated"})
            return dict(tenant_id=tenant.id, name=tenant.name, slug=tenant.slug,
                        commerce_kind=tenant.commerce_kind, operator_user_id=user.id,
                        role=body.role, audit_id=audit_id)

    @router.get("/tenants/{tenant_id}/members")
    async def list_members(tenant_id: str, request: Request,
                            current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            if await db.get(models.Tenant, tenant_id) is None:
                raise HTTPException(404, "tenant not found")
            rows = (await db.execute(select(models.TenantMember, models.User).join(
                models.User, models.User.id == models.TenantMember.user_id).where(
                models.TenantMember.tenant_id == tenant_id).order_by(models.TenantMember.id))).all()
            return [dict(id=member.id, tenant_id=tenant_id, user_id=user.id, role=member.role,
                         user=user_brief(user, user.id)) for member, user in rows]

    @router.post("/tenants/{tenant_id}/self-operated-members/{user_id}")
    async def grant_member(tenant_id: str, user_id: str, request: Request,
                           body: MemberGrantIn | None = None, current: dict = Depends(current_admin)):
        role = body.role if body else "owner"
        async with transaction(request, current) as db:
            await self_tenant(db, tenant_id)
            await operator(db, user_id)
            member = await db.scalar(select(models.TenantMember).where(
                models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == user_id))
            previous = member.role if member else None
            if member is None:
                member = models.TenantMember(tenant_id=tenant_id, user_id=user_id, role=role)
                db.add(member)
            else:
                member.role = role
            await db.flush()
            audit_id = await audit(db, current, "self_operated_member.grant", tenant_id,
                                   {"user_id": user_id, "member_id": member.id,
                                    "previous_role": previous, "role": role})
            return dict(ok=True, tenant_id=tenant_id, user_id=user_id,
                        role=role, commerce_kind="self_operated", audit_id=audit_id)

    @router.delete("/tenants/{tenant_id}/self-operated-members/{user_id}")
    async def revoke_member(tenant_id: str, user_id: str, request: Request,
                            current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            await self_tenant(db, tenant_id)
            member = await db.scalar(select(models.TenantMember).where(
                models.TenantMember.tenant_id == tenant_id, models.TenantMember.user_id == user_id))
            if member is None:
                raise HTTPException(404, "self-operated membership not found")
            audit_id = await audit(db, current, "self_operated_member.revoke", tenant_id,
                                   {"user_id": user_id, "member_id": member.id, "previous_role": member.role})
            await db.delete(member)
            return dict(ok=True, tenant_id=tenant_id, user_id=user_id, revoked=True, audit_id=audit_id)

    @router.get("/users")
    async def list_users(request: Request, limit: int = Query(default=200, ge=1, le=500),
                         current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            users = (await db.scalars(select(models.User).order_by(
                models.User.created_at.desc(), models.User.id).limit(limit))).all()
            return [{**user_brief(user, user.id), "phone": user.phone or "",
                     "disabled_at": user.disabled_at.isoformat() if user.disabled_at else None,
                     "created_at": user.created_at.isoformat(),
                     "tenants": await tenant_choices(db, user.id)} for user in users]

    async def change_disabled(user_id, request, current, disabled):
        async with transaction(request, current) as db:
            user = await db.scalar(select(models.User).where(models.User.id == user_id).with_for_update())
            if user is None:
                raise HTTPException(404, "user not found")
            if disabled and user.id == current["user"].id:
                raise HTTPException(400, "cannot disable yourself")
            previous = user.disabled_at is not None
            user.disabled_at = datetime.now(timezone.utc) if disabled else None
            audit_id = await audit(db, current, "user.disable" if disabled else "user.enable", user.id,
                                   {"previous_disabled": previous, "disabled": disabled})
            return dict(ok=True, user_id=user.id, disabled=disabled, audit_id=audit_id)

    @router.post("/users/{user_id}/disable")
    async def disable_user(user_id: str, request: Request, current: dict = Depends(current_admin)):
        return await change_disabled(user_id, request, current, True)

    @router.post("/users/{user_id}/enable")
    async def enable_user(user_id: str, request: Request, current: dict = Depends(current_admin)):
        return await change_disabled(user_id, request, current, False)

    @router.put("/users/{user_id}/platform-admin", include_in_schema=False)
    @router.put("/users/{user_id}/commerce-admin")
    async def set_commerce_admin(user_id: str, body: CommerceAdminGrantIn, request: Request,
                                 current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            user = await db.scalar(select(models.User).where(models.User.id == user_id).with_for_update())
            if user is None:
                raise HTTPException(404, "user not found")
            if user.id == current["user"].id and not body.grant:
                raise HTTPException(400, "cannot revoke yourself")
            if body.grant and user.disabled_at is not None:
                raise HTTPException(409, "disabled user cannot become a Commerce administrator")
            previous = bool(user.is_commerce_admin)
            user.is_commerce_admin = body.grant
            audit_id = await audit(db, current, "commerce_admin.grant" if body.grant else "commerce_admin.revoke",
                                   user.id, {"previous_grant": previous, "grant": body.grant})
            return dict(ok=True, user_id=user.id, is_commerce_admin=body.grant, audit_id=audit_id)

    @router.get("/identity-audit")
    async def list_audit(request: Request, limit: int = Query(default=100, ge=1, le=500),
                         current: dict = Depends(current_admin)):
        async with transaction(request, current) as db:
            entries = (await db.scalars(select(IdentityAdminAudit).order_by(
                IdentityAdminAudit.created_at.desc(), IdentityAdminAudit.id).limit(limit))).all()
            return [dict(id=entry.id, actor_user_id=entry.actor_user_id,
                         actor_tenant_id=entry.actor_tenant_id, action=entry.action,
                         resource_id=entry.resource_id, details=entry.details,
                         created_at=entry.created_at.isoformat()) for entry in entries]

    app.include_router(router)
