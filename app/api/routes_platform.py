"""平台管理 API：仅平台管理员（JWT padm）可用，跨租户全平台视角。

覆盖：总览指标、租户管理（查看/暂停/恢复/改套餐）、用户管理
（查看/禁用/启用/授予平台管理员）、跨租户运行审计、跨租户风控事件。"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func

from app.api.deps import AuthContext, require_platform_admin
from app.domain.models import (BillingAccount, RiskIncident, Run, RunStatus,
                               Tenant, TenantMember, UsageRecord, User)
from app.infra.db import get_db
from app.infra.redis_client import get_redis

router = APIRouter(prefix="/v1/platform", tags=["platform"])
padm = Depends(require_platform_admin)


# ---------- 总览 ----------
@router.get("/overview")
async def overview(auth: AuthContext = padm, db=Depends(get_db)):
    tenants = await db.scalar(select(func.count()).select_from(Tenant))
    users = await db.scalar(select(func.count()).select_from(User))
    disabled = await db.scalar(select(func.count()).select_from(User).where(
        User.disabled_at.is_not(None)))
    active_runs = await db.scalar(select(func.count()).select_from(Run).where(
        Run.status.in_([RunStatus.running, RunStatus.queued,
                        RunStatus.awaiting_approval])))
    total_runs = await db.scalar(select(func.count()).select_from(Run))
    tokens = await db.scalar(select(func.coalesce(
        func.sum(UsageRecord.quantity), 0)).where(UsageRecord.kind == "tokens"))
    r = await get_redis()
    paused_tenants = 0
    async for _ in r.scan_iter("risk:paused:*", count=200):
        paused_tenants += 1
    return {"tenants": tenants, "users": users, "disabled_users": disabled,
            "active_runs": active_runs, "total_runs": total_runs,
            "total_tokens": int(tokens or 0), "paused_tenants": paused_tenants}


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
        names = {}
        for m in ms:
            tn = await db.get(Tenant, m.tenant_id)
            names[m.tenant_id] = tn.name if tn else m.tenant_id
        out.append({"id": u.id, "email": u.email or "", "phone": u.phone or "",
                    "display_name": u.display_name,
                    "is_platform_admin": u.is_platform_admin,
                    "disabled": u.disabled_at is not None,
                    "disabled_at": u.disabled_at.isoformat() if u.disabled_at else None,
                    "tenants": [{"id": m.tenant_id, "role": m.role,
                                 "name": names.get(m.tenant_id, "")} for m in ms],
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
    await db.commit()
    return {"ok": True}


@router.post("/users/{user_id}/enable", status_code=200)
async def enable_user(user_id: str, auth: AuthContext = padm,
                      db=Depends(get_db)):
    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "user not found")
    u.disabled_at = None
    await db.commit()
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
    await db.commit()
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
