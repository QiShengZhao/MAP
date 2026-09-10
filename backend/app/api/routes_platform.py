"""平台管理 API：仅平台管理员（JWT padm）可用，跨租户全平台视角。

覆盖：总览指标、租户管理（查看/暂停/恢复/改套餐）、用户管理
（查看/禁用/启用/授予平台管理员）、跨租户运行审计、跨租户风控事件。"""
import json
import logging
import re
from datetime import datetime


from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import select, func

from app.api.deps import AuthContext, require_platform_admin
from app.config import settings
from app.domain.models import (BillingAccount, RiskIncident, Run, RunStatus,
                               PLATFORM_TENANT_SLUG, SellerShop, Tenant,
                               TenantMember, TenantPolicy,
                               UsageRecord, User)
from app.infra.db import get_db, set_service_context
from app.infra.redis_client import get_redis
from app.security.access_denial import (allow_platform_admin, allow_user,
                                        deny_platform_admin, deny_user,
                                        is_platform_admin_denied,
                                        is_user_denied)
from app.platform_services.billing import BillingService
from app.analytics.data_api import data_api, shape_endpoint_response
from app.infra.erp_events_client import erp_events_client

log = logging.getLogger("api.platform")
router = APIRouter(prefix="/v1/platform", tags=["platform"])
padm = Depends(require_platform_admin)


# Keep the platform-database counters in one round trip.  This endpoint is
# commonly used during the admin page cold start and the production Platform
# database may be several regions away from the API.  Independent scalar
# queries turn that latency into six sequential network waits; scalar
# subqueries preserve each counter's original semantics without creating a
# cross-join.
async def _platform_counters(db) -> dict[str, int]:
    row = (await db.execute(select(
        select(func.count()).select_from(Tenant).scalar_subquery().label(
            "tenants"),
        select(func.count()).select_from(User).scalar_subquery().label(
            "users"),
        select(func.count()).select_from(User).where(
            User.disabled_at.is_not(None)).scalar_subquery().label(
                "disabled_users"),
        select(func.count()).select_from(Run).where(
            Run.status.in_([RunStatus.running, RunStatus.queued,
                            RunStatus.awaiting_approval])).scalar_subquery().label(
                                "active_runs"),
        select(func.count()).select_from(Run).scalar_subquery().label(
            "total_runs"),
        select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
            UsageRecord.kind == "tokens").scalar_subquery().label(
                "total_tokens"),
    ))).one()._mapping
    return {key: int(row[key] or 0) for key in (
        "tenants", "users", "disabled_users", "active_runs", "total_runs",
        "total_tokens")}




# ---------- 总览 ----------
async def _overview_legacy(tenant_id: str = "", by_tenant: int = 0,
                           auth: AuthContext = padm, db=Depends(get_db)):
    """Join platform counters with Catalog and Order DTO aggregates."""
    from app.infra.commerce_admin_client import (
        catalog_admin_client, order_admin_client)

    counters = await _platform_counters(db)
    tenants = counters["tenants"]
    users = counters["users"]
    disabled = counters["disabled_users"]
    active_runs = counters["active_runs"]
    total_runs = counters["total_runs"]
    tokens = counters["total_tokens"]
    redis = await get_redis()
    paused_tenants = 0
    async for _ in redis.scan_iter("risk:paused:*", count=200):
        paused_tenants += 1

    params = {"tenant_id": tenant_id.strip(), "by_tenant": int(bool(by_tenant))}
    catalog = await catalog_admin_client.request_json(
        "GET", "/internal/platform-admin/overview", params=params)
    order = await order_admin_client.request_json(
        "GET", "/internal/platform-admin/overview", params=params)
    automation = catalog.get("automation", {})
    store_status = "active" if int(order.get("lifetime_paid", 0)) else "greenfield"
    shop = {
        "gmv_cents": int(order.get("gmv_cents", 0)),
        "orders_today": int(order.get("orders_today", 0)),
        "pending_ship": int(order.get("pending_ship", 0)),
        "open_refunds": int(order.get("open_refunds", 0)),
        "low_stock": int(catalog.get("low_stock", 0)),
        "trend": order.get("trend", []),
        "funnel": order.get("funnel", {}),
        "store_status": store_status,
        "store_status_label": "营业中" if store_status == "active" else "未开张",
        "automation": automation,
    }
    if tenant_id.strip():
        shop["filter_tenant_id"] = tenant_id.strip()
    if by_tenant:
        order_tenants = order.get("by_tenant", {})
        stock_tenants = catalog.get("by_tenant", {})
        tenant_rows = (await db.execute(select(Tenant, SellerShop).join(
            SellerShop, SellerShop.tenant_id == Tenant.id))).all()
        shop["by_tenant"] = [{
            "tenant_id": tenant.id, "tenant_name": tenant.name,
            "slug": shop_row.store_slug, "shop_status": shop_row.status,
            "gmv_cents": int(order_tenants.get(tenant.id, {}).get("gmv_cents", 0)),
            "orders": int(order_tenants.get(tenant.id, {}).get("orders", 0)),
            "low_stock": int(stock_tenants.get(tenant.id, 0)),
            "store_status": ("active" if int(
                order_tenants.get(tenant.id, {}).get("orders", 0)) else "greenfield"),
        } for tenant, shop_row in tenant_rows]
    visible_active = int(active_runs or 0) + int(automation.get("active_runs", 0))
    visible_total = int(total_runs or 0) + int(automation.get("total_runs", 0))
    return {"tenants": tenants, "users": users, "disabled_users": disabled,
            "active_runs": visible_active, "total_runs": visible_total,
            "agent_active_runs": int(active_runs or 0),
            "agent_total_runs": int(total_runs or 0),
            "total_tokens": int(tokens or 0), "paused_tenants": paused_tenants,
            "shop": shop}


@router.get("/overview")
async def overview(tenant_id: str = "", by_tenant: int = 0,
                   auth: AuthContext = padm, db=Depends(get_db)):
    """Platform dashboard through the same Data API boundary.

    The platform view is cross-tenant by role, but the Data API still receives
    the authenticated platform tenant as its mandatory security context; the
    requested drill-down remains an internal dimension, never a predicate.
    """
    # Authentication has already validated padm. The platform read must not
    # inherit the administrator's membership tenant as its RLS data scope.
    from app.infra.db import set_service_context
    await set_service_context(db)
    if getattr(settings, "ANALYTICS_DATA_API_ENABLED", True):
        try:
            result = await data_api.query_async(
                "platform_overview", tenant_id=auth.tenant_id, env="prod",
                dimensions={"tenant_filter": tenant_id, "by_tenant": by_tenant,
                            "_db": db})
            return shape_endpoint_response("platform_overview", result)
        except Exception:
            if not getattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", False):
                raise
            log.warning("platform_overview Data API failed; explicit PG fallback",
                        exc_info=True)
    return await _overview_legacy(tenant_id, by_tenant, auth, db)


# ---------- 租户管理 ----------
@router.get("/tenants")
async def list_tenants(limit: int = 100, auth: AuthContext = padm,
                       db=Depends(get_db)):
    tenants = (await db.scalars(
        select(Tenant).order_by(Tenant.created_at.desc()).limit(limit))).all()
    out = []
    r = await get_redis()
    for t in tenants:
        members = await db.scalar(select(func.count()).select_from(TenantMember).where(
            TenantMember.tenant_id == t.id))
        runs = await db.scalar(select(func.count()).select_from(Run).where(
            Run.tenant_id == t.id))
        tokens = await db.scalar(select(func.coalesce(
            func.sum(UsageRecord.quantity), 0)).where(
            UsageRecord.tenant_id == t.id, UsageRecord.kind == "tokens"))
        billing = await db.get(BillingAccount, t.id)
        raw = await r.get(f"risk:paused:{t.id}")
        out.append({"id": t.id, "name": t.name, "slug": t.slug,
                    "commerce_kind": t.commerce_kind,
                    "plan": billing.plan if billing else t.plan,
                    "billing_status": billing.status if billing else "none",
                    "members": members, "runs": runs,
                    "tokens": int(tokens or 0),
                    "paused": bool(raw),
                    "pause_info": json.loads(raw) if raw else None,
                    "created_at": t.created_at.isoformat()})
    return out


class CommerceKindReq(BaseModel):
    """Platform-only ownership switch; public tenant creation cannot set it."""
    commerce_kind: str

    @field_validator("commerce_kind")
    @classmethod
    def valid_kind(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"merchant", "self_operated"}:
            raise ValueError("commerce_kind must be merchant or self_operated")
        return value


class SelfOperatedMemberReq(BaseModel):
    role: str = "owner"

    @field_validator("role")
    @classmethod
    def valid_role(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"owner", "admin", "member"}:
            raise ValueError("invalid tenant member role")
        return value


class CreateSelfOperatedStoreReq(SelfOperatedMemberReq):
    name: str
    slug: str
    operator_user_id: str

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        value = value.strip()
        if not 2 <= len(value) <= 128:
            raise ValueError("name must be 2-128 characters")
        return value

    @field_validator("slug")
    @classmethod
    def valid_slug(cls, value: str) -> str:
        value = value.strip().lower()
        if not 2 <= len(value) <= 64 or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", value):
            raise ValueError("slug must contain lowercase letters, digits and hyphens")
        return value

    @field_validator("operator_user_id")
    @classmethod
    def valid_operator(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("operator_user_id is required")
        return value


@router.post("/self-operated-stores", status_code=201)
async def create_self_operated_store(req: CreateSelfOperatedStoreReq,
                                     auth: AuthContext = padm,
                                     db=Depends(get_db)):
    """Atomically create a self store and grant its initial operator."""
    # 平台管理员在这里写入新租户、成员、策略和店铺门面。不能沿用管理员
    # 自己所属租户的 RLS 上下文，否则生产 PostgreSQL 会拒绝新租户的行。
    await set_service_context(db)
    operator = await db.get(User, req.operator_user_id)
    if not operator:
        raise HTTPException(404, "operator user not found")
    if operator.disabled_at is not None:
        raise HTTPException(409, "disabled accounts cannot operate stores")
    if operator.is_platform_admin:
        raise HTTPException(409, "platform management accounts cannot operate stores")
    if req.slug == PLATFORM_TENANT_SLUG:
        raise HTTPException(409, "reserved platform tenant slug")
    if await db.scalar(select(Tenant).where(Tenant.slug == req.slug)):
        raise HTTPException(409, "tenant slug already taken")
    if await db.scalar(select(SellerShop).where(SellerShop.store_slug == req.slug)):
        raise HTTPException(409, "store slug already taken")
    tenant = Tenant(name=req.name, slug=req.slug, plan="enterprise",
                    commerce_kind="self_operated")
    db.add(tenant)
    await db.flush()
    db.add_all([
        TenantMember(tenant_id=tenant.id, user_id=operator.id, role=req.role),
        TenantPolicy(tenant_id=tenant.id,
                     approval_required_tools=["deploy_to_production"]),
        SellerShop(tenant_id=tenant.id, store_name=req.name,
                   store_slug=req.slug, status="active",
                   commission_rate_bps=0),
    ])
    await db.commit()
    return {"tenant_id": tenant.id, "name": tenant.name, "slug": tenant.slug,
            "commerce_kind": tenant.commerce_kind,
            "operator_user_id": operator.id, "role": req.role}


@router.put("/tenants/{tenant_id}/commerce-kind")
async def set_commerce_kind(tenant_id: str, req: CommerceKindReq,
                            auth: AuthContext = padm, db=Depends(get_db)):
    """Authoritative platform entry point for classifying a commerce tenant."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    if tenant.slug == PLATFORM_TENANT_SLUG and req.commerce_kind != "self_operated":
        raise HTTPException(400, "canonical platform tenant must be self_operated")
    if req.commerce_kind == "self_operated" and not await db.scalar(
            select(SellerShop.id).where(SellerShop.tenant_id == tenant_id)):
        raise HTTPException(409, "tenant has no commerce shop")
    if tenant.commerce_kind == "self_operated" and req.commerce_kind != "self_operated":
        member_count = await db.scalar(select(func.count()).select_from(TenantMember).where(
            TenantMember.tenant_id == tenant_id))
        if member_count:
            raise HTTPException(409, "revoke tenant memberships before changing commerce kind")
    tenant.commerce_kind = req.commerce_kind
    await db.commit()
    return {"ok": True, "tenant_id": tenant.id,
            "commerce_kind": tenant.commerce_kind}


async def _grant_self_member(tenant_id: str, user_id: str, role: str, db) -> dict:
    tenant = await db.get(Tenant, tenant_id)
    user = await db.get(User, user_id)
    if not tenant or not user:
        raise HTTPException(404, "tenant or user not found")
    if tenant.commerce_kind != "self_operated":
        raise HTTPException(409, "tenant is not self_operated")
    if user.is_platform_admin:
        raise HTTPException(409, "platform management accounts cannot operate stores")
    if user.disabled_at is not None:
        raise HTTPException(409, "disabled accounts cannot operate stores")
    memberships = (await db.execute(select(TenantMember, Tenant).join(
        Tenant, Tenant.id == TenantMember.tenant_id).where(
            TenantMember.user_id == user_id))).all()
    # Existing merchant memberships remain usable for buyer/API contexts but
    # are never included in the self-operated ERP projection.
    member = next((m for m, _t in memberships if m.tenant_id == tenant_id), None)
    if member:
        member.role = role
    else:
        member = TenantMember(tenant_id=tenant_id, user_id=user_id, role=role)
        db.add(member)
    await db.commit()
    return {"ok": True, "tenant_id": tenant_id, "user_id": user_id,
            "role": role, "commerce_kind": "self_operated"}


@router.post("/tenants/{tenant_id}/self-operated-members/{user_id}")
async def grant_self_operated_member(tenant_id: str, user_id: str,
                                     req: SelfOperatedMemberReq | None = None,
                                     auth: AuthContext = padm, db=Depends(get_db)):
    return await _grant_self_member(tenant_id, user_id,
                                    (req.role if req else "owner"), db)


@router.delete("/tenants/{tenant_id}/self-operated-members/{user_id}")
async def revoke_self_operated_member(tenant_id: str, user_id: str,
                                      auth: AuthContext = padm, db=Depends(get_db)):
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    if tenant.commerce_kind != "self_operated":
        raise HTTPException(409, "tenant is not self_operated")
    member = await db.scalar(select(TenantMember).where(
        TenantMember.tenant_id == tenant_id, TenantMember.user_id == user_id))
    if not member:
        raise HTTPException(404, "self-operated membership not found")
    await db.delete(member)
    await db.commit()
    return {"ok": True, "tenant_id": tenant_id, "user_id": user_id,
            "revoked": True}


class PlanReq(BaseModel):
    plan: str


@router.put("/tenants/{tenant_id}/plan")
async def set_tenant_plan(tenant_id: str, req: PlanReq,
                          auth: AuthContext = padm, db=Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "tenant not found")
    t.plan = req.plan
    billing = await db.get(BillingAccount, tenant_id)
    if billing:
        billing.plan = req.plan
    await db.commit()
    return {"ok": True}


class PauseReq(BaseModel):
    reason: str = "platform admin manual pause"


@router.post("/tenants/{tenant_id}/pause", status_code=202)
async def pause_tenant(tenant_id: str, req: PauseReq,
                       auth: AuthContext = padm, db=Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "tenant not found")
    r = await get_redis()
    payload = json.dumps({"reason": req.reason, "by": "platform_admin",
                          "user_id": auth.user_id,
                          "at": datetime.utcnow().isoformat()})
    await r.set(f"risk:paused:{tenant_id}", payload)
    await r.publish(f"tenant:{tenant_id}:control",
                    json.dumps({"op": "pause"}))
    return {"status": "paused",
            "note": "takes effect at next safe point; new runs will be blocked"}


@router.post("/tenants/{tenant_id}/resume", status_code=202)
async def resume_tenant(tenant_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "tenant not found")
    r = await get_redis()
    deleted = await r.delete(f"risk:paused:{tenant_id}")
    if not deleted:
        raise HTTPException(409, "tenant is not paused")
    from app.scheduling.scheduler import _requeue_paused_run
    rows = (await db.scalars(select(Run).where(
        Run.tenant_id == tenant_id, Run.status == RunStatus.paused))).all()
    requeued = 0
    for run in rows:
        if await r.exists(f"run:{run.id}:pause"):
            continue
        await _requeue_paused_run(run)
        requeued += 1
    return {"status": "resumed", "runs_requeued": requeued}


# ---------- 用户管理 ----------
@router.get("/users")
async def list_users(limit: int = 200, auth: AuthContext = padm,
                     db=Depends(get_db)):
    users = (await db.scalars(
        select(User).order_by(User.created_at.desc()).limit(limit))).all()
    out = []
    for u in users:
        ms = (await db.scalars(select(TenantMember).where(
            TenantMember.user_id == u.id))).all()
        tenant_meta = {}
        for m in ms:
            tn = await db.get(Tenant, m.tenant_id)
            tenant_meta[m.tenant_id] = {
                "name": tn.name if tn else m.tenant_id,
                "commerce_kind": tn.commerce_kind if tn else "merchant",
            }
        out.append({"id": u.id, "email": u.email or "", "phone": u.phone or "",
                    "display_name": u.display_name,
                    "is_platform_admin": u.is_platform_admin,
                    "disabled": u.disabled_at is not None,
                    "disabled_at": u.disabled_at.isoformat() if u.disabled_at else None,
                    "tenants": [{"id": m.tenant_id, "role": m.role,
                                 **tenant_meta.get(m.tenant_id, {
                                     "name": "", "commerce_kind": "merchant",
                                 })} for m in ms],
                    "created_at": u.created_at.isoformat()})
    return out


@router.post("/users/{user_id}/disable", status_code=200)
async def disable_user(user_id: str, auth: AuthContext = padm,
                       db=Depends(get_db)):
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "user not found")
    if u.id == auth.user_id:
        raise HTTPException(400, "cannot disable yourself")
    u.disabled_at = datetime.utcnow()
    # Fail closed across the two stores: never commit a disabled user without
    # first making every independently deployed JWT verifier reject it.
    redis = await get_redis()
    already_denied = await is_user_denied(redis, u.id)
    if not already_denied:
        await deny_user(redis, u.id)
    try:
        await db.commit()
    except Exception:
        # The DB change did not become durable, so restore the prior marker
        # state.  A cleanup failure remains fail-closed and is surfaced.
        if not already_denied:
            await allow_user(redis, u.id)
        raise
    return {"ok": True}


@router.post("/users/{user_id}/enable", status_code=200)
async def enable_user(user_id: str, auth: AuthContext = padm,
                      db=Depends(get_db)):
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "user not found")
    u.disabled_at = None
    await db.commit()
    await allow_user(await get_redis(), u.id)
    return {"ok": True}


class PlatformAdminReq(BaseModel):
    grant: bool


@router.put("/users/{user_id}/platform-admin")
async def set_platform_admin(user_id: str, req: PlatformAdminReq,
                             auth: AuthContext = padm, db=Depends(get_db)):
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "user not found")
    if u.id == auth.user_id and not req.grant:
        raise HTTPException(400, "cannot revoke yourself")
    u.is_platform_admin = req.grant
    redis = await get_redis()
    if req.grant:
        # Do not make a JWT privileged until the source-of-truth grant commits.
        await db.commit()
        await allow_platform_admin(redis, u.id)
    else:
        # Revocation is fail-closed for every service that trusts the existing
        # padm JWT claim, then the DB transition is committed.
        already_denied = await is_platform_admin_denied(redis, u.id)
        if not already_denied:
            await deny_platform_admin(redis, u.id)
        try:
            await db.commit()
        except Exception:
            if not already_denied:
                await allow_platform_admin(redis, u.id)
            raise
    return {"ok": True}


# ---------- 跨租户运行审计 ----------
@router.get("/runs")
async def list_runs(tenant_id: str | None = None, status: str | None = None,
                    limit: int = 100, auth: AuthContext = padm,
                    db=Depends(get_db)):
    q = select(Run)
    if tenant_id:
        q = q.where(Run.tenant_id == tenant_id)
    if status:
        q = q.where(Run.status == RunStatus(status))
    rows = (await db.scalars(
        q.order_by(Run.created_at.desc()).limit(limit))).all()
    return [{"id": r.id, "tenant_id": r.tenant_id, "status": r.status,
             "usage": r.usage, "error": r.error,
             "created_at": r.created_at.isoformat()} for r in rows]


# ---------- 跨租户风控事件 ----------
@router.get("/incidents")
async def list_incidents(tenant_id: str | None = None, limit: int = 100,
                         auth: AuthContext = padm, db=Depends(get_db)):
    q = select(RiskIncident)
    if tenant_id:
        q = q.where(RiskIncident.tenant_id == tenant_id)
    rows = (await db.scalars(
        q.order_by(RiskIncident.created_at.desc()).limit(limit))).all()
    return [{"id": i.id, "tenant_id": i.tenant_id, "rule_name": i.rule_name,
             "severity": i.severity, "action": i.action,
             "action_executed": i.action_executed,
             "created_at": i.created_at.isoformat()} for i in rows]


@router.get("/audit")
async def list_platform_audit(tenant_id: str | None = None,
                              actor_kind: str | None = None,
                              limit: int = 200, auth: AuthContext = padm,
                              db=Depends(get_db)):
    """平台级审计：区分人类与 agent 操作。"""
    return await erp_events_client.audit_events(
        tenant_id=tenant_id or "", actor_kind=actor_kind or "", limit=limit)


# ---------- 模型网关与租户模型策略 ----------
class ModelPolicyReq(BaseModel):
    allowed_models: list[str] = []
    monthly_token_quota: int = 0   # 0=不限量


@router.get("/model-policy")
async def get_model_policy(tenant_id: str, auth: AuthContext = padm,
                           db=Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "tenant not found")
    acc = await BillingService.get_account(db, tenant_id)
    from app.runtime.model_router import ModelRouter
    return {"tenant_id": tenant_id,
            "allowed_models": (t.settings or {}).get("allowed_models") or [],
            "monthly_token_quota": acc.monthly_token_quota or 0,
            "tokens_used": acc.tokens_used or 0,
            "quota_period_end": acc.quota_period_end.isoformat()
            if acc.quota_period_end else None,
            "available_models": ModelRouter.get().supported_models()}


@router.put("/model-policy")
async def set_model_policy(tenant_id: str, req: ModelPolicyReq,
                           auth: AuthContext = padm, db=Depends(get_db)):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "tenant not found")
    allowed = sorted(set(req.allowed_models))
    settings_ = dict(t.settings or {})
    if allowed:
        settings_["allowed_models"] = allowed
    else:
        settings_.pop("allowed_models", None)   # 空 = 不限制
    t.settings = settings_
    acc = await BillingService.get_account(db, tenant_id)
    if req.monthly_token_quota < 0:
        raise HTTPException(422, "monthly_token_quota must be >= 0")
    acc.monthly_token_quota = req.monthly_token_quota
    # 同步 new-api 令牌模型限制（尽力而为，失败不阻塞保存）
    try:
        from app.platform_services.newapi import get_client
        client = get_client()
        if client.enabled and acc.newapi_token_id:
            await client.update_token(int(acc.newapi_token_id), allowed)
    except Exception:
        log.exception("sync new-api token model limits failed")
    r = await get_redis()
    await r.delete(f"model:allowlist:{tenant_id}")
    await db.commit()
    return {"ok": True, "allowed_models": allowed,
            "monthly_token_quota": acc.monthly_token_quota}


@router.get("/gateway-status")
async def gateway_status(auth: AuthContext = padm, db=Depends(get_db)):
    """new-api 网关连通性、模型与全局用量汇总。"""
    from app.platform_services.newapi import NewApiError, get_client
    client = get_client()
    info = {"enabled": client.enabled,
            "public_url": settings.NEWAPI_PUBLIC_URL,
            "base_url": settings.NEWAPI_BASE_URL}
    if client.enabled:
        try:
            models = await client.list_models()
            info["models"] = models
            info["ok"] = True
        except NewApiError as e:
            info["ok"] = False
            info["error"] = str(e)
    else:
        info["ok"] = False
        info["error"] = "NEWAPI_* 未配置"
    # 全局用量汇总（跨租户令牌消耗）
    used = await db.scalar(select(func.coalesce(
        func.sum(BillingAccount.tokens_used), 0)))
    info["tokens_used_total"] = int(used or 0)
    return info


# ==================== 跨境商城（平台自营） ====================
# Canonical commerce data lives behind Catalog/Order RPC boundaries.
from app.api.routes_platform_commerce import router as commerce_router
router.include_router(commerce_router)
