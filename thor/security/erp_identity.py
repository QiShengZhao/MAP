"""Authoritative ERP account boundary, owned exclusively by Platform."""
from fastapi import HTTPException
from sqlalchemy import select, text
from thor.domain.models import User, Tenant, TenantMember, PLATFORM_TENANT_SLUG
from thor_platform.db import set_service_context, set_tenant_context


async def resolve_erp_identity(db, user_id: str, tenant_id: str, *, enforce_scope: bool = True) -> dict:
    # A trusted identity lookup may see memberships across tenants, never their
    # commerce data. Restore tenant context before returning to the caller.
    await set_service_context(db)
    try:
        user = await db.get(User, user_id)
        if user is None or user.disabled_at is not None:
            raise HTTPException(403, "ERP account unavailable")
        rows = (await db.execute(select(TenantMember, Tenant).join(
            Tenant, Tenant.id == TenantMember.tenant_id).where(
            TenantMember.user_id == user_id))).all()
        active = next(((m, t) for m, t in rows if str(t.id) == str(tenant_id)), None)
        if active is None:
            raise HTTPException(403, "not a member of this tenant")

        # Platform governance is orthogonal to store ownership.  A platform
        # admin may have a login tenant for JWT/RLS context, but that tenant
        # must never turn the account into a store operator.
        if user.is_platform_admin:
            kind = "platform_manager"
            allowed = []
        else:
            def commerce_kind(t: Tenant) -> str:
                value = (getattr(t, "commerce_kind", None) or "").strip()
                if value in {"merchant", "self_operated"}:
                    return value
                # A short compatibility bridge for databases upgraded while
                # requests are in flight.  Migration 0192 removes all NULLs;
                # the canonical slug is never used for a populated field.
                return "self_operated" if t.slug == PLATFORM_TENANT_SLUG else "merchant"

            # A legacy self operator may still retain the registration
            # tenant created before explicit commerce kinds existed.  A
            # self-operated membership is the stronger, scoped grant: expose
            # only self stores and make every merchant tenant unavailable to
            # ERP.  New grants follow the same projection, so a merchant row
            # can never become a self-store operating context.
            self_rows = [(m, t) for m, t in rows
                         if commerce_kind(t) == "self_operated"]
            kind = "self_operated" if self_rows else "merchant"
            allowed = self_rows or [
                (m, t) for m, t in rows if commerce_kind(t) == "merchant"]

        store_access = kind != "platform_manager" and any(
            str(t.id) == str(tenant_id) for _m, t in allowed)
        if enforce_scope and kind == "self_operated" and not store_access:
            raise HTTPException(403, "self-operated account is limited to self-operated stores")
        if enforce_scope and kind == "merchant" and not store_access:
            raise HTTPException(403, "merchant account is limited to merchant stores")
        member, active_tenant = active
        return {"account_type": kind, "tenant_id": tenant_id, "role": member.role,
                "store_access": store_access,
                "tenants": [{"id": t.id, "name": t.name, "role": m.role,
                             "commerce_kind": getattr(t, "commerce_kind", None) or
                             ("self_operated" if t.slug == PLATFORM_TENANT_SLUG else "merchant")}
                            for m, t in allowed]}
    finally:
        if db.bind and db.bind.dialect.name == "postgresql":
            await db.execute(text("SELECT set_config('app.is_service', 'false', false)"))
        await set_tenant_context(db, tenant_id)
