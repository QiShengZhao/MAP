"""平台管理 API：仅平台管理员（JWT padm）可用，跨租户全平台视角。

覆盖：总览指标、租户管理（查看/暂停/恢复/改套餐）、用户管理
（查看/禁用/启用/授予平台管理员）、跨租户运行审计、跨租户风控事件。"""
import json
import logging
from datetime import datetime


from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func

from thor.api.deps import AuthContext, require_platform_admin
from thor.core.config import settings
from thor.domain.models import BillingAccount, RiskIncident, Run, RunStatus, Tenant, TenantMember, UsageRecord, User
from thor.core.db import get_db, set_service_context
from thor.core.redis_client import get_redis
from thor.security.access_denial import allow_platform_admin, allow_user, deny_platform_admin, deny_user, is_platform_admin_denied, is_user_denied
from thor.platform_services.billing import BillingService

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
    """Thor-owned counters; legacy drill-down arguments remain inert."""
    counters = await _platform_counters(db)
    redis = await get_redis()
    paused_tenants = 0
    async for _ in redis.scan_iter("risk:paused:*", count=200):
        paused_tenants += 1
    return {**counters, "agent_active_runs": counters["active_runs"],
            "agent_total_runs": counters["total_runs"],
            "paused_tenants": paused_tenants}


@router.get("/overview")
async def overview(auth: AuthContext = padm, db=Depends(get_db)):
    """Cross-tenant Thor counters after the platform administrator guard."""
    await set_service_context(db)
    return await _overview_legacy(auth=auth, db=db)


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
                    "plan": billing.plan if billing else t.plan,
                    "billing_status": billing.status if billing else "none",
                    "members": members, "runs": runs,
                    "tokens": int(tokens or 0),
                    "paused": bool(raw),
                    "pause_info": json.loads(raw) if raw else None,
                    "created_at": t.created_at.isoformat()})
    return out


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
    from thor.scheduling.scheduler import _requeue_paused_run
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
            }
        out.append({"id": u.id, "email": u.email or "", "phone": u.phone or "",
                    "display_name": u.display_name,
                    "is_platform_admin": u.is_platform_admin,
                    "disabled": u.disabled_at is not None,
                    "disabled_at": u.disabled_at.isoformat() if u.disabled_at else None,
                    "tenants": [{"id": m.tenant_id, "role": m.role,
                                 **tenant_meta.get(m.tenant_id, {
                                     "name": "",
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
    from thor.llm_runtime.model_router import ModelRouter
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
        from thor.platform_services.newapi import get_client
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
    from thor.platform_services.newapi import NewApiError, get_client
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
