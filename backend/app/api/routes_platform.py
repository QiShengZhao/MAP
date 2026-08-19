"""平台管理 API：仅平台管理员（JWT padm）可用，跨租户全平台视角。

覆盖：总览指标、租户管理（查看/暂停/恢复/改套餐）、用户管理
（查看/禁用/启用/授予平台管理员）、跨租户运行审计、跨租户风控事件。"""
import json
import logging
import re
from datetime import datetime, timedelta

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, func, or_, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import AuthContext, require_platform_admin
from app.config import settings
from app.domain.models import (BillingAccount, Order, OrderItem, Product,
                               OpsAutomationRun, PaymentChannel,
                               RefundRequest, RiskIncident, Run, RunStatus,
                               SellerLedgerEntry, SellerPayout, SellerShop,
                               Shipment, ShipmentItem, ShippingZone,
                               ShopCoupon, ShopFunnelEvent,
                               ShopImage,
                               ProductReview, ProductVariant,
                               ReturnRequest, ShopBlogPost, ShopCategory,
                               ShopNewsletterSubscriber, ShopReferral, TaxRule,
                               Tenant, PlatformContent,
                               TenantMember, TrackingEvent,
                               UsageRecord, User)
from app.infra.db import get_db
from app.infra.redis_client import get_redis
from app.platform_services.billing import BillingService
from MAPstore.backend.platform_services.carriers import (
    RegistrationResult, get_carrier_adapter)
from app.analytics.data_api import data_api, shape_endpoint_response

log = logging.getLogger("api.platform")
router = APIRouter(prefix="/v1/platform", tags=["platform"])
padm = Depends(require_platform_admin)


async def _invalidate_catalog(db, tenant_id: str) -> None:
    """商品写路径后失效平台/商户前台目录缓存。"""
    from app.infra.simple_cache import invalidate_prefix
    await invalidate_prefix(f"cat:list:{tenant_id}|")
    await invalidate_prefix("cat:tree:")
    await invalidate_prefix("ctn:")


# ---------- 总览 ----------
async def _overview_legacy(tenant_id: str = "", by_tenant: int = 0,
                           auth: AuthContext = padm, db=Depends(get_db)):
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

    from MAPstore.services.shop_order import order_statemachine as osm
    paid_statuses = list(osm.PAID_STATUSES)
    filter_tid = (tenant_id or "").strip() or None

    def _order_scope(*extra):
        conds = [Order.is_test.is_(False), *extra]
        if filter_tid:
            conds.append(Order.tenant_id == filter_tid)
        return conds

    # 商城运营指标（可按 tenant_id 下钻）
    gmv = await db.scalar(select(func.coalesce(
        func.sum(Order.total_cents), 0)).where(
        *_order_scope(Order.status.in_(paid_statuses))))
    today_start = datetime.utcnow().replace(
        hour=0, minute=0, second=0, microsecond=0)
    orders_today = await db.scalar(select(func.count()).select_from(Order)
                                   .where(*_order_scope(
                                       Order.created_at >= today_start,
                                       Order.status != "cancelled")))
    # 待发货＝已付款 + 发了一部分。漏掉 partially_shipped 会让「还有货要发」
    # 的订单从看板上消失，运营以为发完了。
    pending_ship = await db.scalar(select(func.count()).select_from(Order)
                                   .where(*_order_scope(
                                       Order.status.in_(
                                           [osm.PAID,
                                            osm.PARTIALLY_SHIPPED]))))
    open_refunds_q = select(func.count()).select_from(RefundRequest).where(
        RefundRequest.status == "pending")
    if filter_tid:
        open_refunds_q = open_refunds_q.where(
            RefundRequest.tenant_id == filter_tid)
    open_refunds = await db.scalar(open_refunds_q)
    low_stock_q = select(func.count()).select_from(Product).where(
        Product.active.is_(True), Product.stock <= Product.safety_stock)
    low_var_q = select(func.count()).select_from(ProductVariant).where(
        ProductVariant.active.is_(True),
        ProductVariant.stock <= ProductVariant.safety_stock)
    if filter_tid:
        low_stock_q = low_stock_q.where(Product.tenant_id == filter_tid)
        low_var_q = low_var_q.where(ProductVariant.tenant_id == filter_tid)
    low_stock = await db.scalar(low_stock_q)
    low_stock_variants = await db.scalar(low_var_q)
    # 近 7 日销售趋势（含当日）：单次窗口查询，内存按日聚合
    day0 = today_start - timedelta(days=6)
    agg: dict = {}
    for created_at, total_cents in (await db.execute(
            select(Order.created_at, Order.total_cents).where(
                *_order_scope(Order.created_at >= day0,
                              Order.status.in_(paid_statuses))))).all():
        key = created_at.date()
        cnt, gmv_c = agg.get(key, (0, 0))
        agg[key] = (cnt + 1, gmv_c + total_cents)
    trend = []
    for i in range(6, -1, -1):
        day = today_start - timedelta(days=i)
        cnt, gmv_c = agg.get(day.date(), (0, 0))
        trend.append({"date": day.strftime("%m-%d"),
                      "orders": cnt, "gmv_cents": gmv_c})
    # 近 7 日转化漏斗（与物流 tracking_events 无关）
    funnel_names = ("product_view", "add_to_cart", "begin_checkout",
                    "payment_redirect", "payment_success", "payment_fail")
    funnel = {name: 0 for name in funnel_names}
    for name, cnt in (await db.execute(
            select(ShopFunnelEvent.event, func.count())
            .where(ShopFunnelEvent.created_at >= day0)
            .group_by(ShopFunnelEvent.event))).all():
        if name in funnel:
            funnel[name] = int(cnt or 0)
    auto_active = await db.scalar(select(func.count()).select_from(
        OpsAutomationRun).where(OpsAutomationRun.status == "running"))
    auto_total = await db.scalar(select(func.count()).select_from(
        OpsAutomationRun))
    actions_today = 0
    for actions in (await db.scalars(
            select(OpsAutomationRun.actions).where(
                OpsAutomationRun.created_at >= today_start))).all():
        actions_today += len(actions or [])
    # 运营自动化也计入 Run 可见性，避免 overview 长期 Runs=0 无法反映自动任务
    visible_active = int(active_runs or 0) + int(auto_active or 0)
    visible_total = int(total_runs or 0) + int(auto_total or 0)

    # #30：绿地 vs 正常营业——有过真实成交才算 active，否则标注未开张
    lifetime_paid = await db.scalar(select(func.count()).select_from(Order)
                                    .where(*_order_scope(
                                        Order.status.in_(paid_statuses))))
    store_status = "active" if int(lifetime_paid or 0) > 0 else "greenfield"
    store_label = "营业中" if store_status == "active" else "未开张"

    shop = {"gmv_cents": int(gmv or 0),
            "orders_today": int(orders_today or 0),
            "pending_ship": int(pending_ship or 0),
            "open_refunds": int(open_refunds or 0),
            "low_stock": int((low_stock or 0) + (low_stock_variants or 0)),
            "trend": trend,
            "funnel": funnel,
            "store_status": store_status,
            "store_status_label": store_label,
            "automation": {
                "active_runs": int(auto_active or 0),
                "total_runs": int(auto_total or 0),
                "actions_today": actions_today,
            }}
    if filter_tid:
        shop["filter_tenant_id"] = filter_tid

    # #32：按租户拆分 GMV / 订单 / 低库存
    if by_tenant:
        tenant_rows = (await db.scalars(select(Tenant))).all()
        gmv_rows = dict((await db.execute(
            select(Order.tenant_id, func.coalesce(func.sum(Order.total_cents), 0))
            .where(Order.is_test.is_(False), Order.status.in_(paid_statuses))
            .group_by(Order.tenant_id))).all())
        order_rows = dict((await db.execute(
            select(Order.tenant_id, func.count())
            .where(Order.is_test.is_(False), Order.status.in_(paid_statuses))
            .group_by(Order.tenant_id))).all())
        stock_rows = dict((await db.execute(
            select(Product.tenant_id, func.count())
            .where(Product.active.is_(True),
                   Product.stock <= Product.safety_stock)
            .group_by(Product.tenant_id))).all())
        shop["by_tenant"] = [{
            "tenant_id": t.id,
            "tenant_name": t.name,
            "slug": t.slug,
            "gmv_cents": int(gmv_rows.get(t.id, 0) or 0),
            "orders": int(order_rows.get(t.id, 0) or 0),
            "low_stock": int(stock_rows.get(t.id, 0) or 0),
            "store_status": ("active" if int(order_rows.get(t.id, 0) or 0) > 0
                             else "greenfield"),
        } for t in tenant_rows]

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


@router.get("/audit")
async def list_platform_audit(tenant_id: str | None = None,
                              actor_kind: str | None = None,
                              limit: int = 200, auth: AuthContext = padm,
                              db=Depends(get_db)):
    """平台级审计：区分人类与 agent 操作。"""
    from MAPstore.backend.domain.erp_models import ErpAuditEvent
    q = select(ErpAuditEvent)
    if tenant_id:
        q = q.where(ErpAuditEvent.tenant_id == tenant_id)
    if actor_kind:
        q = q.where(ErpAuditEvent.actor_kind == actor_kind)
    rows = (await db.scalars(
        q.order_by(ErpAuditEvent.created_at.desc()).limit(limit))).all()
    return [{
        "id": r.id,
        "tenant_id": r.tenant_id,
        "actor_id": r.actor_id,
        "actor_kind": getattr(r, "actor_kind", "user"),
        "action": r.action,
        "entity_type": r.entity_type,
        "entity_id": r.entity_id,
        "before_json": r.before_json,
        "after_json": r.after_json,
        "created_at": r.created_at.isoformat(),
    } for r in rows]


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

def _product_public(p: Product) -> dict:
    return {"id": p.id, "slug": getattr(p, "slug", None) or p.id,
            "name": p.name, "description": p.description,
            "image_url": p.image_url, "price_cents": p.price_cents,
            "currency": p.currency, "stock": p.stock,
            "safety_stock": p.safety_stock, "weight_g": p.weight_g,
            "option_names": getattr(p, "option_names", None) or [],
            "category_id": getattr(p, "category_id", "") or "",
            "zone_id": p.zone_id, "active": p.active,
            "compliance_required": p.compliance_required,
            "battery": p.battery,
            "certifications": p.certifications or [],
            "payment_provider": getattr(p, "payment_provider", "waffo"),
            "waffo_product_id": p.waffo_product_id,
            "names": getattr(p, "names", None) or {},
            "descriptions": getattr(p, "descriptions", None) or {},
            "compare_at_price_cents": getattr(
                p, "compare_at_price_cents", 0) or 0,
            "tags": getattr(p, "tags", None) or [],
            "created_at": p.created_at.isoformat()}


class ProductIn(BaseModel):
    name: str
    description: str = ""
    image_url: str = ""
    price_cents: int = 0
    currency: str = "USD"
    stock: int = 0
    safety_stock: int = Field(5, ge=0)
    weight_g: int = 0
    # 规格维度名及顺序，如 ["Size", "Color"]；为空即无规格商品
    option_names: list = Field(default_factory=list)
    category_id: str = ""
    zone_id: str | None = None
    active: bool = True
    compliance_required: bool = False
    battery: bool = False
    certifications: list[dict] = Field(default_factory=list)
    payment_provider: str = "waffo"  # stripe（实体商品）/ waffo（数字商品）
    waffo_product_id: str = ""
    # 划线价（原价）：> price_cents 时前台展示折扣并进入 sale 合集；0=不促销
    compare_at_price_cents: int = Field(0, ge=0)
    # 运营标签，前台 /v1/shop/collections/{handle} 按标签取货
    tags: list[str] | None = None
    # 多语言文案：{locale: 文案}，如 {"ja": "…", "zh-CN": "…"}，缺失回落主档；
    # None 表示不修改（更新场景），创建时缺省为空 dict
    names: dict | None = None
    descriptions: dict | None = None
    slug: str | None = None


class ProductPatchIn(BaseModel):
    """部分更新：全部字段可选，仅更新显式传入的字段。"""
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    image_url: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    currency: str | None = None
    stock: int | None = Field(default=None, ge=0)
    safety_stock: int | None = Field(default=None, ge=0)
    weight_g: int | None = Field(default=None, ge=0)
    option_names: list | None = None
    category_id: str | None = None
    zone_id: str | None = None
    active: bool | None = None
    compliance_required: bool | None = None
    battery: bool | None = None
    certifications: list[dict] | None = None
    payment_provider: str | None = None
    waffo_product_id: str | None = None
    names: dict | None = None
    descriptions: dict | None = None
    compare_at_price_cents: int | None = Field(default=None, ge=0)
    tags: list | None = None
    slug: str | None = None


class ProductBatchItem(BaseModel):
    product_id: str
    data: dict


class ProductBatchIn(BaseModel):
    items: list[ProductBatchItem] = Field(min_length=1, max_length=500)


class ProductBatchCreateItem(BaseModel):
    data: dict
    variants: list[dict] = Field(default_factory=list)


class ProductBatchCreateIn(BaseModel):
    items: list[ProductBatchCreateItem] = Field(min_length=1, max_length=100)

# 商品文案里出现这些认证标志，就必须有对应证书兜底，否则属于虚假宣传。
# 各语种译文都保留了拉丁字母缩写（「CE/FCC 认证」「CE/FCC-zertifiziert」），
# 所以按标志本身匹配即可覆盖全部 20 个语种，不必逐语种维护关键词表。
_CERT_CLAIM_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("UN38.3", re.compile(r"UN\s?38[.\-\s]?3", re.I)),
    ("FCC", re.compile(r"\bFCC\b")),
    # CE 是两个字母，必须排除 ICE/PIECE 这类词内命中；大小写敏感只认标志写法
    ("CE", re.compile(r"(?<![A-Za-z])CE(?![A-Za-z])")),
    ("ROHS", re.compile(r"\bRoHS\b", re.I)),
    ("EN71", re.compile(r"\bEN\s?71\b", re.I)),
    ("UKCA", re.compile(r"\bUKCA\b", re.I)),
    ("PSE", re.compile(r"\bPSE\b")),
    ("CCC", re.compile(r"\bCCC\b")),
    ("REACH", re.compile(r"\bREACH\b")),
)


def _norm_cert_type(raw) -> str:
    """证书类型归一：UN 38.3 / un38-3 / RoHS 都要能和文案里的写法对上。"""
    s = str(raw or "").upper().replace(" ", "").replace("_", "")
    if re.fullmatch(r"UN38[.\-]?3", s):
        return "UN38.3"
    return s.replace("-", "")


def _held_cert_types(certifications) -> set[str]:
    return {_norm_cert_type(c.get("type")) for c in certifications
            if isinstance(c, dict) and c.get("type")}


def _validate_certification_claims(req: ProductIn) -> None:
    """文案声称的认证必须有证书支撑。

    合规守卫原本只在 compliance_required=true 时才生效，而没证书的商品恰恰
    只能保持 compliance_required=false——于是「描述写 CE/FCC certified、
    certifications 为空」这种虚假宣传反而是唯一走得通的路径。所以这条校验
    与 compliance_required 无关，只要商品在售就必须成立。
    """
    if not req.active:
        return
    text = f"{req.name}\n{req.description}"
    held = _held_cert_types(req.certifications)
    missing = [claim for claim, pat in _CERT_CLAIM_RULES
               if pat.search(text) and claim not in held]
    if missing:
        raise HTTPException(
            400, "product text claims uncertified marks: "
                 + ", ".join(missing)
                 + "; add the matching certifications or remove the claim")


def _validate_product_compliance(req: ProductIn) -> None:
    if req.active:
        if req.price_cents <= 0:
            raise HTTPException(422, "上架商品必须填写售价（大于 0）")
        if not (req.category_id or "").strip():
            raise HTTPException(422, "上架商品必须选择分类")
    _validate_certification_claims(req)
    if not req.active or not req.compliance_required:
        return
    certifications = req.certifications
    for cert in certifications:
        if (not isinstance(cert, dict)
                or not cert.get("type")
                or not cert.get("number")
                or not isinstance(cert.get("markets"), list)
                or not cert["markets"]):
            raise HTTPException(
                400, "each certification requires type, number and markets")
        expires = str(cert.get("expires_at") or "")[:10]
        if expires and expires < datetime.utcnow().date().isoformat():
            raise HTTPException(
                400, f"certification {cert['type']} expired at {expires}")
    if req.battery and "UN38.3" not in _held_cert_types(certifications):
        raise HTTPException(400, "battery product requires UN38.3 certification")
    if not certifications:
        raise HTTPException(400, "active compliant product requires certifications")


@router.get("/products")
async def list_products(auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(Product).where(Product.tenant_id == ptid)
                             .order_by(Product.created_at.desc()))).all()
    return {"products": [_product_public(p) for p in rows],
            "low_stock_threshold": settings.SHOP_LOW_STOCK_THRESHOLD}


@router.post("/products")
async def create_product(req: ProductIn, auth: AuthContext = padm,
                         db=Depends(get_db)):
    _validate_product_compliance(req)
    from MAPstore.services.shop_common import platform_tenant_id
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    ptid = await platform_tenant_id(db)
    data = req.model_dump(exclude_none=True)
    explicit = data.pop("slug", None)
    p = Product(tenant_id=ptid, **data)
    p.slug = await allocate_product_slug(db, ptid, p.name, slug=explicit)
    db.add(p)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _product_public(p)


@router.post("/products/batch")
async def update_products_batch(req: ProductBatchIn,
                                auth: AuthContext = padm,
                                db=Depends(get_db)):
    """一次提交多条商品更新，逐条返回结果，失败项不影响其他项。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    results = []
    for item in req.items:
        try:
            product_req = ProductIn(**item.data)
            _validate_product_compliance(product_req)
            product = await db.scalar(select(Product).where(
                Product.id == item.product_id, Product.tenant_id == ptid))
            if not product:
                raise HTTPException(404, "product not found")
            dumped = product_req.model_dump(exclude_none=True)
            explicit = dumped.pop("slug", None)
            for key, value in dumped.items():
                setattr(product, key, value)
            from MAPstore.services.shop_catalog.api import allocate_product_slug
            if explicit is not None:
                product.slug = await allocate_product_slug(
                    db, ptid, product.name, slug=explicit,
                    exclude_id=product.id)
            elif not (product.slug or "").strip():
                product.slug = await allocate_product_slug(
                    db, ptid, product.name, exclude_id=product.id)
            results.append({"product_id": item.product_id, "ok": True,
                            "product": _product_public(product)})
        except (HTTPException, ValueError) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            results.append({"product_id": item.product_id, "ok": False,
                            "error": detail})
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return {"results": results}


@router.post("/products/batch-create")
async def create_products_batch(req: ProductBatchCreateIn,
                                auth: AuthContext = padm,
                                db=Depends(get_db)):
    """一次提交多条商品创建（每条可带 variants），逐条返回结果，
    失败项不影响其他项。有规格的商品主档 stock 置 0，库存下沉到规格层。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    results = []
    for item in req.items:
        item_name = str(item.data.get("name", ""))[:80]
        try:
            # savepoint：单条失败只回滚本条，不影响其他项
            async with db.begin_nested():
                product_req = ProductIn(**item.data)
                _validate_product_compliance(product_req)
                if item.variants:
                    product_req.stock = 0  # 库存下沉到规格层
                p = Product(tenant_id=ptid, **{k: v for k, v in
                    product_req.model_dump(exclude_none=True).items()
                    if k != "slug"})
                from MAPstore.services.shop_catalog.api import allocate_product_slug
                p.slug = await allocate_product_slug(
                    db, ptid, p.name, slug=product_req.slug)
                db.add(p)
                await db.flush()
                created_variants = []
                for i, vs in enumerate(item.variants):
                    v_req = VariantIn(**vs)
                    v_req.sort_order = v_req.sort_order or i
                    sku = v_req.sku.strip()
                    dup = await db.scalar(select(ProductVariant).where(
                        ProductVariant.tenant_id == ptid,
                        ProductVariant.sku == sku))
                    if dup:
                        raise HTTPException(409, f"sku already exists: {sku}")
                    v = ProductVariant(
                        tenant_id=ptid, product_id=p.id,
                        **{**v_req.model_dump(), "sku": sku})
                    db.add(v)
                    await db.flush()
                    created_variants.append(_variant_admin(v))
            results.append({"product_id": p.id, "name": item_name,
                            "ok": True, "product": _product_public(p),
                            "variants": created_variants})
        except (HTTPException, ValueError, IntegrityError) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            results.append({"name": item_name, "ok": False,
                            "error": detail})
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return {"results": results}


@router.get("/products/{product_id}")
async def get_product(product_id: str, auth: AuthContext = padm,
                       db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    return _product_public(p)


@router.put("/products/{product_id}")
async def update_product(product_id: str, req: ProductPatchIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    data = req.model_dump(exclude_none=True)
    explicit_slug = data.pop("slug", None)
    # 合并后的完整视图参与上架 + 合规校验（与创建/批量口径一致）
    merged = ProductIn(
        name=data.get("name", p.name),
        description=data.get("description", p.description),
        image_url=data.get("image_url", p.image_url),
        price_cents=data.get("price_cents", p.price_cents),
        currency=data.get("currency", p.currency),
        stock=data.get("stock", p.stock),
        safety_stock=data.get("safety_stock", p.safety_stock),
        weight_g=data.get("weight_g", p.weight_g),
        option_names=data.get("option_names", p.option_names or []),
        category_id=data.get("category_id", p.category_id),
        zone_id=data.get("zone_id", p.zone_id),
        active=data.get("active", p.active),
        compliance_required=data.get("compliance_required",
                                     p.compliance_required),
        battery=data.get("battery", p.battery),
        certifications=data.get("certifications", p.certifications or []),
        payment_provider=data.get("payment_provider", p.payment_provider),
        waffo_product_id=data.get("waffo_product_id", p.waffo_product_id),
        names=data.get("names", p.names or {}),
        descriptions=data.get("descriptions", p.descriptions or {}),
        compare_at_price_cents=data.get("compare_at_price_cents",
                                        p.compare_at_price_cents),
        tags=data.get("tags", p.tags or []),
    )
    _validate_product_compliance(merged)
    for k, v in data.items():
        setattr(p, k, v)
    if explicit_slug is not None:
        p.slug = await allocate_product_slug(
            db, ptid, p.name, slug=explicit_slug, exclude_id=p.id)
    elif not (p.slug or "").strip():
        p.slug = await allocate_product_slug(
            db, ptid, p.name, exclude_id=p.id)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _product_public(p)


@router.delete("/products/{product_id}")
async def delete_product(product_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p:
        raise HTTPException(404, "product not found")
    # 先清规格，避免外键悬挂；历史订单持快照，删商品不影响已成交订单
    for v in (await db.scalars(select(ProductVariant).where(
            ProductVariant.product_id == product_id))).all():
        await db.delete(v)
    await db.delete(p)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return {"ok": True}


# ---------- 退货单（RMA） ----------
class ReturnApproveIn(BaseModel):
    return_address: dict = Field(default_factory=dict)
    refund_amount_cents: int | None = Field(None, ge=0)
    restock: bool = True
    note: str = Field("", max_length=1000)


class ReturnRejectIn(BaseModel):
    note: str = Field("", max_length=1000)


def _return_admin(r: ReturnRequest, order=None, buyer=None) -> dict:
    return {"id": r.id, "rma_no": r.rma_no, "order_id": r.order_id,
            "order_no": order.order_no if order else "",
            "buyer_email": (buyer.email if buyer else "")
                           or (getattr(order, "guest_email", "") or ""),
            "status": r.status, "reason": r.reason, "items": r.items or [],
            "refund_amount_cents": r.refund_amount_cents,
            "restock": r.restock, "return_address": r.return_address or {},
            "carrier": r.carrier, "tracking_no": r.tracking_no,
            "note": r.note, "refund_id": r.refund_id,
            "created_at": r.created_at.isoformat(),
            "received_at": r.received_at.isoformat() if r.received_at else None,
            "refunded_at": (r.refunded_at.isoformat()
                            if r.refunded_at else None)}


@router.get("/returns")
async def list_returns(status: str = "", limit: int = 200,
                       auth: AuthContext = padm, db=Depends(get_db)):
    q = select(ReturnRequest).order_by(
        ReturnRequest.created_at.desc()).limit(limit)
    if status:
        q = q.where(ReturnRequest.status == status)
    rows = (await db.scalars(q)).all()
    orders = {o.id: o for o in (await db.scalars(select(Order).where(
        Order.id.in_({r.order_id for r in rows})))).all()} if rows else {}
    users = {u.id: u for u in (await db.scalars(select(User).where(
        User.id.in_({r.user_id for r in rows if r.user_id})))).all()} \
        if rows else {}
    return {"returns": [
        _return_admin(r, orders.get(r.order_id), users.get(r.user_id))
        for r in rows]}


async def _get_return(db, return_id: str) -> ReturnRequest:
    r = await db.get(ReturnRequest, return_id)
    if not r:
        raise HTTPException(404, "return not found")
    return r


def _guard_transition(current: str, target: str) -> None:
    from MAPstore.backend.platform_services.shop_rma import (InvalidReturnTransition,
                                                ensure_transition)
    try:
        ensure_transition(current, target)
    except InvalidReturnTransition as e:
        raise HTTPException(409, str(e))


@router.post("/returns/{return_id}/approve")
async def approve_return(return_id: str, req: ReturnApproveIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    """批准退货：下发退货地址与 RMA 号，等买家寄回。此时不退款、不动库存。"""
    from MAPstore.backend.platform_services.shop_rma import APPROVED
    r = await _get_return(db, return_id)
    _guard_transition(r.status, APPROVED)
    if not req.return_address:
        raise HTTPException(400, "return_address required so the buyer knows "
                                 "where to ship the goods back")
    r.status = APPROVED
    r.return_address = req.return_address
    r.restock = req.restock
    if req.refund_amount_cents is not None:
        order = await db.get(Order, r.order_id)
        cap = order.total_cents if order else req.refund_amount_cents
        if req.refund_amount_cents > cap:
            raise HTTPException(400, "refund amount exceeds order total")
        r.refund_amount_cents = req.refund_amount_cents
    if req.note:
        r.note = req.note.strip()
    r.reviewed_by = auth.user_id
    r.approved_at = datetime.utcnow()
    await db.commit()
    return _return_admin(r)


@router.post("/returns/{return_id}/reject")
async def reject_return(return_id: str, req: ReturnRejectIn,
                        auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.backend.platform_services.shop_rma import REJECTED
    r = await _get_return(db, return_id)
    _guard_transition(r.status, REJECTED)
    r.status = REJECTED
    r.note = req.note.strip()
    r.reviewed_by = auth.user_id
    await db.commit()
    return _return_admin(r)


class ReturnInspectionIn(BaseModel):
    order_item_id: str
    received_qty: int = Field(..., ge=0, le=99)
    condition: str = Field("", max_length=16)
    disposition: str = Field("", max_length=16)
    note: str = Field("", max_length=255)


class ReceiveReturnIn(BaseModel):
    """留空表示不做行级质检，沿用整单 ``restock`` 开关。"""
    items: list[ReturnInspectionIn] | None = None


@router.post("/returns/{return_id}/receive")
async def receive_return(return_id: str, body: ReceiveReturnIn | None = None,
                         auth: AuthContext = padm, db=Depends(get_db)):
    """仓库确认收到退货：此时才回补库存（钱与货必须都到位才动库存）。

    B7-2 起可按行录质检结论（实收件数 / 品相 / 处置），**只回补判定可转售的
    件数**。不传 ``items`` 时沿用旧行为：按申请量、由整单 ``restock`` 开关
    决定——仓库还没接上质检流程时，行为逐件不变。
    """
    from MAPstore.backend.platform_services.shop_rma import RECEIVED
    r = await _get_return(db, return_id)
    _guard_transition(r.status, RECEIVED)
    from MAPstore.backend.platform_services import shop_rma as _rma_mod
    rows = await _ensure_return_items(db, r)
    if body is not None and body.items:
        await _record_inspection(db, r, rows, body.items)
    elif r.restock:
        # 没有质检数据：复述旧口径——申请量即实收量，且全部可转售
        for row in rows:
            row.received_qty = row.requested_qty
            row.disposition = _rma_mod.RESELL
    r.status = RECEIVED
    r.received_at = datetime.utcnow()
    restocked = await _restock_return_items(db, r, rows)
    await db.commit()
    return {**_return_admin(r), "restocked_units": restocked,
            "inspection": [_inspection_public(x) for x in rows]}


def _inspection_public(row) -> dict:
    return {"order_item_id": row.order_item_id,
            "requested_qty": row.requested_qty,
            "received_qty": row.received_qty,
            "condition": row.condition, "disposition": row.disposition,
            "note": row.note}


async def _ensure_return_items(db, r: ReturnRequest) -> list:
    """取该退货单的行级记录；存量单据首次访问时按 JSON 快照惰性补齐。

    0088 已回填过一次，这里兜的是**回填之后、本次部署之前**新建的单据——
    两个时间点之间建的退货单没有子表行。缺行时静默按申请量回补库存，会让
    质检结论对不上账，所以宁可在这里补出来。
    """
    from app.domain.models import ReturnRequestItem

    rows = list(await db.scalars(select(ReturnRequestItem).where(
        ReturnRequestItem.return_request_id == r.id)))
    if rows:
        return rows
    for line in (r.items or []):
        oid = (line or {}).get("order_item_id") or ""
        qty = int((line or {}).get("qty") or 0)
        if not oid or qty <= 0:
            continue
        row = ReturnRequestItem(tenant_id=r.tenant_id, return_request_id=r.id,
                                order_item_id=oid, requested_qty=qty)
        db.add(row)
        rows.append(row)
    await db.flush()
    return rows


async def _record_inspection(db, r: ReturnRequest, rows: list,
                             entries: list) -> None:
    """把质检录入写进行级记录；校验不过转 400。"""
    from MAPstore.backend.platform_services import shop_rma as _rma_mod
    by_item = {row.order_item_id: row for row in rows}
    for e in entries:
        row = by_item.get(e.order_item_id)
        if row is None:
            raise HTTPException(
                400, f"order item not in this return: {e.order_item_id}")
        try:
            _rma_mod.validate_inspection(e.received_qty, row.requested_qty,
                                         e.condition, e.disposition)
        except ValueError as err:
            raise HTTPException(400, str(err))
        row.received_qty = e.received_qty
        row.condition = e.condition
        row.disposition = e.disposition
        row.note = e.note


async def _restock_return_items(db, r: ReturnRequest, rows: list) -> int:
    """按**质检结论**回补库存，有规格补到 SKU，无规格补到商品主档。

    B7-2 起依据从「申请了几件」改成「实收几件、其中判定可转售几件」：报废件
    加回库存等于把卖不出去的货算成可卖，超卖正是这么来的。

    只加 ``stock``、**不动** ``reserved_stock``：退货是货已经出库又寄回来，
    当初下单占的那笔预留在发货时（``fulfill_out``）就释放了，这里再减一次会
    把预留扣成负数，进而让后续下单的可售量算多。这与 ``_restock_order``
    （取消未发货订单）的处境相反——那边货没出过库，预留还挂着，必须一并释放。

    ⚠️ batchB-plan §9.2 的 B7-3 写着「补 ``reserved_stock`` 处理」，**那条是错
    的**，已在计划里勘误。照它改会引入一个负预留的资损口。
    """
    from MAPstore.backend.platform_services.shop_rma import RESELL

    total = 0
    for row in rows:
        if (row.disposition or "") != RESELL:
            continue                # 报废/翻新件不回补可售库存
        item = await db.get(OrderItem, row.order_item_id or "")
        if not item:
            continue
        qty = max(0, int(row.received_qty or 0))
        if qty <= 0:
            continue
        vid = getattr(item, "variant_id", "") or ""
        model, rid = (ProductVariant, vid) if vid else (Product,
                                                        item.product_id)
        await db.execute(update(model).where(model.id == rid)
                         .values(stock=model.stock + qty))
        total += qty
    return total


async def _received_vs_requested(db, r: ReturnRequest) -> tuple[int, int]:
    """(实收件数, 申请件数)。**没有质检数据时返回 (0, 0)**，表示不封顶。

    区分「质检了、实收 0 件」和「没质检」很重要：前者该退 0，后者该按原额退。
    用 ``received_qty`` 全为 0 来判会把两者混成一个——所以看 ``disposition``
    有没有被填过，那是质检发生过的唯一痕迹。
    """
    from app.domain.models import ReturnRequestItem

    rows = list(await db.scalars(select(ReturnRequestItem).where(
        ReturnRequestItem.return_request_id == r.id)))
    if not rows or not any((x.disposition or "") for x in rows):
        return 0, 0
    return (sum(max(0, int(x.received_qty or 0)) for x in rows),
            sum(max(0, int(x.requested_qty or 0)) for x in rows))


async def _mark_lines_refunded(db, r: ReturnRequest) -> None:
    """把退货件数累加进 ``OrderItem.refunded_qty``，并挡住超退。

    累计不得超过该行订购量：同一订单可以有多张退货单（分批退），逐张各自
    校验「不超过 qty」是不够的——两张各退一半都合法，加起来就退满了；再来
    第三张仍会通过。这里按累计值判，才是真正的闸门。
    """
    for line in (r.items or []):
        item = await db.get(OrderItem, line.get("order_item_id") or "")
        if not item:
            continue
        qty = int(line.get("qty") or 0)
        if qty <= 0:
            continue
        room = max(0, int(item.qty or 0) - int(item.refunded_qty or 0))
        if qty > room:
            raise HTTPException(
                409, f"return qty {qty} exceeds unrefunded {room} "
                     f"for {item.product_name}")
        item.refunded_qty = int(item.refunded_qty or 0) + qty


@router.post("/returns/{return_id}/refund")
async def refund_return(return_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    """收货后执行退款，完成整条退货闭环。"""
    from MAPstore.backend.platform_services.shop_rma import REFUNDED
    from MAPstore.backend.platform_services.payment import PaymentError
    r = await _get_return(db, return_id)
    _guard_transition(r.status, REFUNDED)
    order = await db.get(Order, r.order_id)
    if not order:
        raise HTTPException(404, "order not found")
    # refund_amount_cents = 行净额 + 行税额（B3-3）。冲回商家分账**只能用行净
    # 额**：税与运费归平台、不进结算基数，把税一起冲走等于从商家账上扣掉平台
    # 代收的钱。历史退货单没有行级税额，税部分为 0，两者相等，行为不变。
    from MAPstore.backend.platform_services.shop_rma import refundable_tax_cents
    # 退款按**实收**封顶（B7-2 的延伸）。退款发生在 received 之后，此刻已经
    # 知道实际收到几件——买家申请退 3 件、只寄回 1 件，仍按 3 件退就是拿质检
    # 结论当摆设。有质检数据才封顶；没有的（旧单据、未录质检）行为不变。
    from MAPstore.backend.platform_services.shop_tax import _round_div
    recv, req = await _received_vs_requested(db, r)
    full = max(0, int(r.refund_amount_cents or 0))
    amount = full if (req <= 0 or recv >= req) else _round_div(full * recv, req)
    tax_part = refundable_tax_cents(r.items or [])
    if amount < full:
        # 税与货款按同一个比例缩，拆分才自洽：分别取整会让
        # goods_part = amount - tax_part 差出一两分，冲回商家的基数就偏了
        tax_part = _round_div(tax_part * recv, req)
    goods_part = max(0, amount - tax_part)
    try:
        # 退货已收到，库存在 receive 阶段回补过，这里只走退款。
        refund, _ = await _execute_order_refund(
            db, order, amount, restock=False, goods_cents=goods_part)
    except PaymentError as e:
        raise HTTPException(502, f"refund failed: {e}")
    # 行级已退件数：B1-3 建了这一列，此前没有任何写入方，行级派生因此看不到
    # 退货进度。没有它，「退了几件、还剩几件」只能靠翻 RMA 单据推断。
    await _mark_lines_refunded(db, r)
    r.status = REFUNDED
    r.refund_id = refund.get("id", "")
    r.refunded_at = datetime.utcnow()
    await db.commit()
    return {**_return_admin(r), "refunded_cents": order.refunded_cents}


# ---------- 商品分类 ----------
class CategoryIn(BaseModel):
    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    names: dict | None = None
    description: str = Field("", max_length=1000)
    parent_id: str = ""
    sort_order: int = 0
    active: bool = True


def _category_admin(c: ShopCategory) -> dict:
    return {"id": c.id, "slug": c.slug, "name": c.name,
            "names": getattr(c, "names", None) or {},
            "description": c.description, "parent_id": c.parent_id,
            "sort_order": c.sort_order, "active": c.active}


@router.get("/categories")
async def admin_list_categories(auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShopCategory).where(
        ShopCategory.tenant_id == ptid)
        .order_by(ShopCategory.sort_order, ShopCategory.name))).all()
    return {"categories": [_category_admin(c) for c in rows]}


async def _check_category_parent(db, tenant_id: str, parent_id: str,
                                 self_id: str = "") -> None:
    """父分类必须存在且本身是一级；只允许两层，避免导航失控。"""
    if not parent_id:
        return
    if parent_id == self_id:
        raise HTTPException(400, "category cannot be its own parent")
    parent = await db.get(ShopCategory, parent_id)
    if not parent or parent.tenant_id != tenant_id:
        raise HTTPException(404, "parent category not found")
    if parent.parent_id:
        raise HTTPException(400, "only two levels of categories are supported")


@router.post("/categories")
async def create_category(req: CategoryIn, auth: AuthContext = padm,
                          db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    slug = req.slug.strip().lower()
    dup = await db.scalar(select(ShopCategory).where(
        ShopCategory.tenant_id == ptid, ShopCategory.slug == slug))
    if dup:
        raise HTTPException(409, "slug already exists")
    await _check_category_parent(db, ptid, req.parent_id)
    c = ShopCategory(tenant_id=ptid, **{**req.model_dump(), "slug": slug})
    db.add(c)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _category_admin(c)


@router.put("/categories/{category_id}")
async def update_category(category_id: str, req: CategoryIn,
                          auth: AuthContext = padm, db=Depends(get_db)):
    c = await db.get(ShopCategory, category_id)
    if not c:
        raise HTTPException(404, "category not found")
    slug = req.slug.strip().lower()
    dup = await db.scalar(select(ShopCategory).where(
        ShopCategory.tenant_id == c.tenant_id, ShopCategory.slug == slug,
        ShopCategory.id != category_id))
    if dup:
        raise HTTPException(409, "slug already exists")
    await _check_category_parent(db, c.tenant_id, req.parent_id, category_id)
    for k, v in req.model_dump().items():
        setattr(c, k, slug if k == "slug" else v)
    await db.commit()
    await _invalidate_catalog(db, c.tenant_id)
    return _category_admin(c)


@router.delete("/categories/{category_id}")
async def delete_category(category_id: str, auth: AuthContext = padm,
                          db=Depends(get_db)):
    c = await db.get(ShopCategory, category_id)
    if not c:
        raise HTTPException(404, "category not found")
    kids = await db.scalar(select(func.count()).select_from(ShopCategory)
                           .where(ShopCategory.parent_id == category_id))
    if kids:
        raise HTTPException(409, "category has sub-categories")
    # 商品不阻塞删除，改为解绑（分类是组织方式，不是商品的必要属性）
    await db.execute(update(Product).where(Product.category_id == category_id)
                     .values(category_id=""))
    await db.delete(c)
    await db.commit()
    await _invalidate_catalog(db, c.tenant_id)
    return {"ok": True}


# ---------- 商品评价审核 ----------
class ReviewModerationIn(BaseModel):
    status: str = "published"          # published | rejected | pending
    reply: str = Field("", max_length=2000)


@router.get("/reviews")
async def admin_list_reviews(status: str = "", limit: int = 200,
                             auth: AuthContext = padm, db=Depends(get_db)):
    q = select(ProductReview).order_by(
        ProductReview.created_at.desc()).limit(limit)
    if status:
        q = q.where(ProductReview.status == status)
    rows = (await db.scalars(q)).all()
    products = {p.id: p for p in (await db.scalars(select(Product).where(
        Product.id.in_({r.product_id for r in rows})))).all()} if rows else {}
    users = {u.id: u for u in (await db.scalars(select(User).where(
        User.id.in_({r.user_id for r in rows})))).all()} if rows else {}
    return {"reviews": [{
        "id": r.id, "product_id": r.product_id,
        "product_name": products[r.product_id].name
        if r.product_id in products else "",
        "variant_sku": r.variant_sku, "rating": r.rating, "title": r.title,
        "body": r.body, "display_name": r.display_name,
        "buyer_email": users[r.user_id].email if r.user_id in users else "",
        "status": r.status, "reply": r.reply, "order_id": r.order_id,
        "created_at": r.created_at.isoformat()} for r in rows]}


@router.post("/reviews/{review_id}/moderate")
async def moderate_review(review_id: str, req: ReviewModerationIn,
                          auth: AuthContext = padm, db=Depends(get_db)):
    """审核评价：发布 / 拒绝，并可附商家回复。"""
    if req.status not in ("published", "rejected", "pending"):
        raise HTTPException(400, "invalid status")
    r = await db.get(ProductReview, review_id)
    if not r:
        raise HTTPException(404, "review not found")
    r.status = req.status
    if req.reply:
        r.reply = req.reply.strip()
    r.reviewed_by = auth.user_id
    await db.commit()
    return {"ok": True, "status": r.status}


@router.delete("/reviews/{review_id}")
async def delete_review(review_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    r = await db.get(ProductReview, review_id)
    if not r:
        raise HTTPException(404, "review not found")
    await db.delete(r)
    await db.commit()
    return {"ok": True}


# ---------- 商品规格（SKU） ----------
class VariantIn(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    options: dict = Field(default_factory=dict)
    price_cents: int = Field(0, ge=0)   # 0 = 继承商品主档
    stock: int = Field(0, ge=0)
    safety_stock: int = Field(5, ge=0)
    weight_g: int = Field(0, ge=0)      # 0 = 继承商品主档
    image_url: str = Field("", max_length=512)
    sort_order: int = 0
    active: bool = True


def _variant_admin(v: ProductVariant) -> dict:
    return {"id": v.id, "product_id": v.product_id, "sku": v.sku,
            "options": v.options or {}, "price_cents": v.price_cents,
            "stock": v.stock, "safety_stock": v.safety_stock,
            "weight_g": v.weight_g,
            "image_url": v.image_url, "sort_order": v.sort_order,
            "active": v.active}


@router.get("/products/{product_id}/variants")
async def list_variants(product_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    rows = (await db.scalars(select(ProductVariant).where(
        ProductVariant.product_id == product_id)
        .order_by(ProductVariant.sort_order, ProductVariant.sku))).all()
    return {"variants": [_variant_admin(v) for v in rows]}


@router.post("/products/{product_id}/variants")
async def create_variant(product_id: str, req: VariantIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    product = await db.get(Product, product_id)
    if not product:
        raise HTTPException(404, "product not found")
    sku = req.sku.strip()
    dup = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == product.tenant_id,
        ProductVariant.sku == sku))
    if dup:
        raise HTTPException(409, "sku already exists")
    v = ProductVariant(tenant_id=product.tenant_id, product_id=product_id,
                       **{**req.model_dump(), "sku": sku})
    db.add(v)
    await db.commit()
    return _variant_admin(v)


@router.put("/variants/{variant_id}")
async def update_variant(variant_id: str, req: VariantIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    v = await db.get(ProductVariant, variant_id)
    if not v:
        raise HTTPException(404, "variant not found")
    sku = req.sku.strip()
    dup = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == v.tenant_id, ProductVariant.sku == sku,
        ProductVariant.id != variant_id))
    if dup:
        raise HTTPException(409, "sku already exists")
    for k, val in req.model_dump().items():
        setattr(v, k, sku if k == "sku" else val)
    await db.commit()
    return _variant_admin(v)


@router.delete("/variants/{variant_id}")
async def delete_variant(variant_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    v = await db.get(ProductVariant, variant_id)
    if not v:
        raise HTTPException(404, "variant not found")
    # 有未完结订单引用时禁止硬删，避免退款回补库存找不到归属
    live = await db.scalar(select(func.count()).select_from(OrderItem)
                           .join(Order, Order.id == OrderItem.order_id)
                           .where(OrderItem.variant_id == variant_id,
                                  Order.status.in_(["pending_payment", "paid",
                                                    "shipped"])))
    if live:
        raise HTTPException(
            409, "variant referenced by open orders; deactivate it instead")
    await db.delete(v)
    await db.commit()
    return {"ok": True}


class ZoneIn(BaseModel):
    name: str
    countries: list = []
    base_fee_cents: int = 0
    addl_item_fee_cents: int = 0
    # 计重运费：超出 free_weight_g 的部分按每千克 per_kg_fee_cents 加收（0 = 不计重）
    per_kg_fee_cents: int = 0
    free_weight_g: int = 0
    currency: str = "USD"
    warehouse: str = ""


def _zone_public(z: ShippingZone) -> dict:
    return {"id": z.id, "name": z.name, "countries": z.countries,
            "base_fee_cents": z.base_fee_cents,
            "addl_item_fee_cents": z.addl_item_fee_cents,
            "per_kg_fee_cents": getattr(z, "per_kg_fee_cents", 0) or 0,
            "free_weight_g": getattr(z, "free_weight_g", 0) or 0,
            "currency": getattr(z, "currency", None) or "USD",
            "warehouse": getattr(z, "warehouse", None) or ""}


@router.get("/shipping-zones")
async def list_zones(auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id == ptid))).all()
    return {"zones": [_zone_public(z) for z in rows]}


@router.post("/shipping-zones")
async def create_zone(req: ZoneIn, auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    z = ShippingZone(tenant_id=ptid, **req.model_dump())
    db.add(z)
    await db.commit()
    return _zone_public(z)


@router.put("/shipping-zones/{zone_id}")
async def update_zone(zone_id: str, req: ZoneIn, auth: AuthContext = padm,
                      db=Depends(get_db)):
    z = await db.get(ShippingZone, zone_id)
    if not z:
        raise HTTPException(404, "zone not found")
    for k, v in req.model_dump().items():
        setattr(z, k, v)
    await db.commit()
    return _zone_public(z)


@router.delete("/shipping-zones/{zone_id}")
async def delete_zone(zone_id: str, auth: AuthContext = padm, db=Depends(get_db)):
    z = await db.get(ShippingZone, zone_id)
    if not z:
        raise HTTPException(404, "zone not found")
    ref = await db.scalar(select(func.count()).select_from(Product).where(
        Product.zone_id == zone_id))
    if ref:
        raise HTTPException(409, "zone is referenced by products")
    await db.delete(z)
    await db.commit()
    return {"ok": True}


# ---------- 税规（增值税 / 关税 / 贸易术语） ----------
class TaxRuleIn(BaseModel):
    country: str = Field("", max_length=2)   # 空串 = 兜底规则
    name: str = Field("", max_length=128)
    kind: str = "vat"                        # vat | gst | sales_tax
    rate_bps: int = Field(0, ge=0, le=10_000)
    duty_rate_bps: int = Field(0, ge=0, le=10_000)
    de_minimis_cents: int = Field(0, ge=0)
    de_minimis_waives_tax: bool = False
    incoterm: str = "DDP"                    # DDP 代收 | DDU 买家收货时付
    price_includes_tax: bool = False
    shipping_taxable: bool = True
    tax_id: str = Field("", max_length=64)
    active: bool = True


def _tax_rule_public(r: TaxRule) -> dict:
    return {"id": r.id, "country": r.country, "name": r.name, "kind": r.kind,
            "rate_bps": r.rate_bps, "duty_rate_bps": r.duty_rate_bps,
            "de_minimis_cents": r.de_minimis_cents,
            "de_minimis_waives_tax": r.de_minimis_waives_tax,
            "incoterm": r.incoterm,
            "price_includes_tax": r.price_includes_tax,
            "shipping_taxable": r.shipping_taxable,
            "tax_id": r.tax_id, "active": r.active}


def _normalize_tax_rule(req: TaxRuleIn) -> dict:
    from MAPstore.backend.platform_services.shop_tax import INCOTERMS
    data = req.model_dump()
    data["country"] = (data["country"] or "").strip().upper()
    if data["incoterm"] not in INCOTERMS:
        raise HTTPException(400, f"incoterm must be one of {list(INCOTERMS)}")
    if data["kind"] not in ("vat", "gst", "sales_tax"):
        raise HTTPException(400, "kind must be vat / gst / sales_tax")
    return data


@router.get("/tax-rules")
async def list_tax_rules(auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(TaxRule).where(
        TaxRule.tenant_id == ptid).order_by(TaxRule.country))).all()
    return {"tax_rules": [_tax_rule_public(r) for r in rows]}


@router.post("/tax-rules")
async def create_tax_rule(req: TaxRuleIn, auth: AuthContext = padm,
                          db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    data = _normalize_tax_rule(req)
    dup = await db.scalar(select(TaxRule).where(
        TaxRule.tenant_id == ptid, TaxRule.country == data["country"]))
    if dup:
        raise HTTPException(409, "tax rule for this country already exists")
    r = TaxRule(tenant_id=ptid, **data)
    db.add(r)
    await db.commit()
    return _tax_rule_public(r)


@router.put("/tax-rules/{rule_id}")
async def update_tax_rule(rule_id: str, req: TaxRuleIn,
                          auth: AuthContext = padm, db=Depends(get_db)):
    r = await db.get(TaxRule, rule_id)
    if not r:
        raise HTTPException(404, "tax rule not found")
    data = _normalize_tax_rule(req)
    dup = await db.scalar(select(TaxRule).where(
        TaxRule.tenant_id == r.tenant_id, TaxRule.country == data["country"],
        TaxRule.id != rule_id))
    if dup:
        raise HTTPException(409, "tax rule for this country already exists")
    for k, v in data.items():
        setattr(r, k, v)
    await db.commit()
    return _tax_rule_public(r)


@router.delete("/tax-rules/{rule_id}")
async def delete_tax_rule(rule_id: str, auth: AuthContext = padm,
                          db=Depends(get_db)):
    r = await db.get(TaxRule, rule_id)
    if not r:
        raise HTTPException(404, "tax rule not found")
    await db.delete(r)
    await db.commit()
    return {"ok": True}


# ---------- 支付通道（二期批次 B · B6-4） ----------
# 三条硬规则（secret_box.py）在路由层的落点：
#   写入即加密（require_secret_box，主密钥未配置 = 503 拒绝存储，不降级）；
#   读取永不回显明文（响应只有 secret_masked + key_version，密文也不出）；
#   读写记审计（复用 record_audit，快照里同样只有掩码）。
class PaymentChannelIn(BaseModel):
    # 与 Order.payment_provider 同宽同风格：小写标识符，当路由键用
    provider: str = Field(..., min_length=2, max_length=16,
                          pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str = Field("", max_length=128)
    enabled: bool = False
    countries: list[str] = Field(default_factory=list)
    currencies: list[str] = Field(default_factory=list)
    priority: int = Field(100, ge=0, le=10_000)
    capabilities: dict = Field(default_factory=dict)
    # 明文只进不出。更新时空串 = 保持现有密文不变；要抹掉用 clear_secret。
    secret: str = Field("", max_length=1024)
    clear_secret: bool = False


def _channel_public(c: PaymentChannel) -> dict:
    # 有意不含 secret_ciphertext：密文出 API 等于把「拿到 DB 备份 ≠ 拿到
    # 密钥」的边界送出去一半，掩码 + 信封版本足够管理端排查。
    return {"id": c.id, "provider": c.provider,
            "display_name": c.display_name, "enabled": c.enabled,
            "countries": c.countries, "currencies": c.currencies,
            "priority": c.priority, "capabilities": c.capabilities,
            "secret_masked": c.secret_masked, "key_version": c.key_version,
            "has_secret": bool(c.secret_ciphertext),
            "last_error": c.last_error,
            "updated_at": c.updated_at.isoformat() if c.updated_at else ""}


def _channel_codes(values: list[str], width: int) -> list[str]:
    out: list[str] = []
    for v in values:
        v = (v or "").strip().upper()
        if not v:
            continue
        if len(v) != width:
            raise HTTPException(400, f"expected ISO code of length {width}: {v!r}")
        if v not in out:
            out.append(v)
    return out


def _store_secret(c: PaymentChannel, secret: str) -> None:
    from app.security.secret_box import (ENVELOPE_VERSION, SecretBoxError,
                                         require_secret_box)
    try:
        box = require_secret_box()
    except SecretBoxError as e:
        # 主密钥未配置/坏配置 → 拒绝存储并把原因说清，绝不降级存明文
        raise HTTPException(503, str(e))
    c.secret_ciphertext = box.encrypt(secret)
    c.secret_masked = box.mask(secret)
    c.key_version = ENVELOPE_VERSION


@router.get("/payment-channels")
async def list_payment_channels(auth: AuthContext = padm, db=Depends(get_db)):
    from app.security.secret_box import SecretBoxError, get_secret_box
    from MAPstore.services.shop_erp.audit import record_audit
    rows = (await db.scalars(select(PaymentChannel).order_by(
        PaymentChannel.priority, PaymentChannel.provider))).all()
    record_audit(db, auth, action="payment_channel.viewed",
                 entity_type="payment_channel",
                 metadata={"providers": [c.provider for c in rows]})
    await db.commit()
    try:
        configured = get_secret_box() is not None
    except SecretBoxError:
        # 坏配置对「能不能录入」的答案同样是不能；具体报错留给写路径给出
        configured = False
    return {"channels": [_channel_public(c) for c in rows],
            "secret_box_configured": configured}


@router.post("/payment-channels")
async def create_payment_channel(req: PaymentChannelIn,
                                 auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_erp.audit import record_audit
    dup = await db.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == req.provider))
    if dup:
        raise HTTPException(409, "payment channel already exists")
    c = PaymentChannel(
        provider=req.provider, display_name=req.display_name,
        enabled=req.enabled,
        countries=_channel_codes(req.countries, 2),
        currencies=_channel_codes(req.currencies, 3),
        priority=req.priority, capabilities=req.capabilities)
    if req.secret:
        _store_secret(c, req.secret)
    db.add(c)
    await db.flush()
    record_audit(db, auth, action="payment_channel.created",
                 entity_type="payment_channel", entity_id=c.provider,
                 after=_channel_public(c))
    await db.commit()
    return _channel_public(c)


@router.put("/payment-channels/{provider}")
async def update_payment_channel(provider: str, req: PaymentChannelIn,
                                 auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_erp.audit import record_audit
    c = await db.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == provider))
    if not c:
        raise HTTPException(404, "payment channel not found")
    if req.provider != provider:
        # 订单按 provider 名路由退款；改名等于让存量订单指向不存在的通道
        raise HTTPException(400, "provider is immutable; create a new channel")
    before = _channel_public(c)
    c.display_name = req.display_name
    c.enabled = req.enabled
    c.countries = _channel_codes(req.countries, 2)
    c.currencies = _channel_codes(req.currencies, 3)
    c.priority = req.priority
    c.capabilities = req.capabilities
    if req.clear_secret:
        c.secret_ciphertext = ""
        c.secret_masked = ""
        c.key_version = ""
    elif req.secret:
        _store_secret(c, req.secret)
    record_audit(db, auth, action="payment_channel.updated",
                 entity_type="payment_channel", entity_id=c.provider,
                 before=before, after=_channel_public(c))
    await db.commit()
    return _channel_public(c)


@router.delete("/payment-channels/{provider}")
async def delete_payment_channel(provider: str, auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_erp.audit import record_audit
    c = await db.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == provider))
    if not c:
        raise HTTPException(404, "payment channel not found")
    if c.enabled:
        # 在线通道直接删掉会让选路与存量订单退款当场失去目标——先停用
        raise HTTPException(409, "disable the channel before deleting it")
    record_audit(db, auth, action="payment_channel.deleted",
                 entity_type="payment_channel", entity_id=c.provider,
                 before=_channel_public(c))
    await db.delete(c)
    await db.commit()
    return {"ok": True}


@router.post("/payment-channels/{provider}/probe")
async def probe_payment_channel(provider: str, auth: AuthContext = padm,
                                db=Depends(get_db)):
    """连通性自测（B6-6）：解密密钥、调 provider.ping()，结果写进 last_error。

    明文永不出响应。失败只记 last_error，不 500——管理员要看的是
    「这通道现在能不能用」，不是栈。
    """
    from MAPstore.backend.platform_services.payment import get_payment_provider
    from MAPstore.services.shop_erp.audit import record_audit
    c = await db.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == provider))
    if not c:
        raise HTTPException(404, "payment channel not found")
    inst = await get_payment_provider(db, c.provider)
    result = await inst.ping()
    c.last_error = "" if result.get("ok") else (
        result.get("error") or "probe failed")[:500]
    record_audit(db, auth, action="payment_channel.probed",
                 entity_type="payment_channel", entity_id=c.provider,
                 after={"ok": bool(result.get("ok")),
                        "last_error": c.last_error})
    await db.commit()
    body = _channel_public(c)
    body["ok"] = bool(result.get("ok"))
    body["error"] = c.last_error
    return body


async def _batch_order_context(db, orders: list):
    """订单列表页/导出共用：一次性批量加载订单行、买家、运单，消除 N+1。

    返回 (items_by_order, user_by_id, shipments_by_order)。

    第三项是**列表**而非单条。原来是 ``{s.order_id: s}``，B2-1 去掉 order_id
    唯一约束后这种写法不会报错，而是后一条静默盖掉前一条——列表页上的运单号
    会随查询顺序变来变去。
    """
    items_by_order: dict[str, list] = {}
    user_by_id: dict[str, User] = {}
    shipments_by_order: dict[str, list] = {}
    if not orders:
        return items_by_order, user_by_id, shipments_by_order
    order_ids = [o.id for o in orders]
    for it in (await db.scalars(select(OrderItem).where(
            OrderItem.order_id.in_(order_ids)))).all():
        items_by_order.setdefault(it.order_id, []).append(it)
    user_by_id = {u.id: u for u in (await db.scalars(select(User).where(
        User.id.in_({o.user_id for o in orders})))).all()}
    for s in (await db.scalars(
            select(Shipment).where(Shipment.order_id.in_(order_ids))
            .order_by(Shipment.shipped_at))).all():
        shipments_by_order.setdefault(s.order_id, []).append(s)
    return items_by_order, user_by_id, shipments_by_order


@router.get("/orders")
async def list_orders(status: str = "", q: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    query = select(Order).order_by(Order.created_at.desc())
    if status:
        query = query.where(Order.status == status)
    kw = q.strip()
    if kw:
        # 订单号模糊匹配 或 买家邮箱匹配（先查 user_id 集合）
        uids = (await db.scalars(select(User.id).where(
            User.email.like(f"%{kw}%")))).all()
        conds = [Order.order_no.like(f"%{kw.upper()}%")]
        if uids:
            conds.append(Order.user_id.in_(uids))
        query = query.where(or_(*conds))
    rows = (await db.scalars(query.limit(200))).all()
    items_map, user_map, shipment_map = await _batch_order_context(db, rows)
    out = []
    for o in rows:
        items = items_map.get(o.id, [])
        buyer = user_map.get(o.user_id)
        shipments = shipment_map.get(o.id, [])
        out.append({"id": o.id, "order_no": o.order_no, "status": o.status,
                    "is_test": bool(getattr(o, "is_test", False)),
                    "subtotal_cents": o.subtotal_cents,
                    "shipping_fee_cents": o.shipping_fee_cents,
                    "discount_cents": o.discount_cents,
                    "coupon_code": o.coupon_code,
                    "total_cents": o.total_cents, "currency": o.currency,
                    # 访客订单没有账号，联系方式取下单时填的邮箱
                    "buyer_email": (buyer.email if buyer else "")
                                   or (getattr(o, "guest_email", "") or ""),
                    "is_guest": not o.user_id,
                    "address": o.address,
                    "items": [{"product_name": i.product_name, "qty": i.qty,
                               "unit_price_cents": i.unit_price_cents}
                              for i in items],
                    "shipments": [{"id": s.id, "carrier": s.carrier,
                                   "tracking_no": s.tracking_no,
                                   "status": s.status} for s in shipments],
                    # 兼容字段：取**最近**一条，不是任取一条
                    "shipment": None if not shipments else {
                        "id": shipments[-1].id,
                        "carrier": shipments[-1].carrier,
                        "tracking_no": shipments[-1].tracking_no,
                        "status": shipments[-1].status},
                    "paid_at": o.paid_at.isoformat() if o.paid_at else None,
                    "created_at": o.created_at.isoformat()})
    return {"orders": out}


class ShipIn(BaseModel):
    carrier: str
    tracking_no: str


@router.get("/orders/export.csv")
async def export_orders_csv(auth: AuthContext = padm, db=Depends(get_db)):
    """全平台商城订单 CSV 导出（财务对账/批量打单），UTF-8 BOM 兼容 Excel。"""
    import csv, io
    from fastapi import Response
    rows = (await db.scalars(
        select(Order).order_by(Order.created_at.desc()).limit(10000))).all()
    items_map, user_map, _ = await _batch_order_context(db, rows)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["订单号", "状态", "币种", "小计(元)", "运费(元)",
                "税费(元)", "关税(元)", "贸易术语", "总额(元)",
                "下单时间", "支付时间", "商品清单", "买家邮箱",
                "收件人", "电话", "国家", "详细地址"])
    for o in rows:
        items = items_map.get(o.id, [])
        buyer = user_map.get(o.user_id)
        addr = o.address or {}
        w.writerow([
            o.order_no, o.status, o.currency,
            f"{o.subtotal_cents / 100:.2f}",
            f"{o.shipping_fee_cents / 100:.2f}",
            f"{(getattr(o, 'tax_cents', 0) or 0) / 100:.2f}",
            f"{(getattr(o, 'duty_cents', 0) or 0) / 100:.2f}",
            getattr(o, "incoterm", "DDP") or "DDP",
            f"{o.total_cents / 100:.2f}",
            o.created_at.isoformat() if o.created_at else "",
            o.paid_at.isoformat() if o.paid_at else "",
            " | ".join(f"{i.product_name} x{i.qty}" for i in items),
            (buyer.email if buyer else "")
            or (getattr(o, "guest_email", "") or ""),
            addr.get("name", ""), addr.get("phone", ""),
            addr.get("country", ""),
            ", ".join(x for x in [addr.get("line1"), addr.get("line2"),
                                   addr.get("city"), addr.get("state"),
                                   addr.get("zip")] if x),
        ])
    data = "\ufeff" + buf.getvalue()  # BOM：Excel 中文不乱码
    return Response(content=data.encode("utf-8"), media_type="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename=orders_export.csv"})


@router.post("/orders/{order_id}/ship")
async def ship_order(order_id: str, req: ShipIn, auth: AuthContext = padm,
                     db=Depends(get_db)):
    # 必须在函数开头导入：函数体内任意位置的 import 都会把 osm 变成整个函数的
    # 局部名，放在中段就让上面的状态守卫 UnboundLocalError。
    from MAPstore.services.shop_order import order_statemachine as osm
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "order not found")
    if order.status not in osm.SHIPPABLE_STATUSES:
        raise HTTPException(409, f"order not shippable in status '{order.status}'")
    existing = await db.scalar(select(Shipment).where(
        Shipment.order_id == order.id))
    if existing:
        raise HTTPException(409, "already shipped")
    # 结束读取事务，避免外部网络调用期间持有数据库连接。
    await db.rollback()

    # 仅对已支持承运商调用外部适配器；未知承运商保留手工发货。
    adapter = get_carrier_adapter(req.carrier)
    registration = RegistrationResult()
    if adapter is not None and adapter.enabled:
        try:
            result = await adapter.register(req.tracking_no)
            if not isinstance(result, RegistrationResult):
                raise TypeError("carrier returned invalid registration result")
            registration = result
        except Exception:
            log.exception("carrier registration failed: %s", req.tracking_no)

    # 重新读取并在短事务内确认状态，抵御注册期间的并发发货请求。
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "order not found")
    if order.status not in osm.SHIPPABLE_STATUSES:
        raise HTTPException(409, f"order not shippable in status '{order.status}'")
    existing = await db.scalar(select(Shipment).where(
        Shipment.order_id == order.id))
    if existing:
        raise HTTPException(409, "already shipped")
    shipment = Shipment(tenant_id=order.tenant_id, order_id=order.id,
                        carrier=req.carrier, tracking_no=req.tracking_no)
    if registration.tracking_number:
        shipment.track17_num = registration.tracking_number
        shipment.track17_registered = True
    elif registration.registered:
        shipment.track17_registered = True
    db.add(shipment)
    await db.flush()
    # 这条路是**整单发货**（ShipIn 没有行级子集参数），所以每行都发满。必须
    # 回写行级量与运单明细：不写的话行上仍是 shipped_qty=0，退款时会被判成
    # 「未发货」而整单回补库存——账面凭空多出根本没退回来的货。
    lines = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id).with_for_update())).all()
    for line in lines:
        pending = max(0, int(line.qty or 0) - int(line.shipped_qty or 0))
        if pending <= 0:
            continue
        line.shipped_qty = int(line.qty or 0)
        db.add(ShipmentItem(tenant_id=order.tenant_id, shipment_id=shipment.id,
                            order_item_id=line.id, qty=pending))
    try:
        await osm.transition(db, order, osm.SHIPPED, reason="admin ship")
    except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as e:
        # 上面只查了「有没有 Shipment」，没查订单状态：已退款/已取消的订单
        # 此前照样能被标记发货。现在由状态机兜住。
        await db.rollback()
        raise HTTPException(409, str(e))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "already shipped")
    from MAPstore.backend.platform_services.shop_mail import notify_shipped
    await notify_shipped(db, order, shipment)
    return {"shipment_id": shipment.id, "status": order.status,
            "track17_registered": shipment.track17_registered}


class RefundIn(BaseModel):
    # 部分退款金额（分）；省略表示退剩余全部
    amount_cents: int | None = Field(None, ge=1)


@router.post("/orders/{order_id}/refund")
async def refund_order(order_id: str, req: RefundIn | None = None,
                       auth: AuthContext = padm, db=Depends(get_db)):
    """退款（仅 Stripe 通道）：默认退剩余全额，可指定金额部分退；
    全额退且未发货时回补库存。"""
    from MAPstore.backend.platform_services.payment import PaymentError
    from MAPstore.services.shop_order import order_statemachine as osm
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "order not found")
    if order.status not in osm.REFUNDABLE_STATUSES:
        raise HTTPException(
            409, f"order not refundable in status '{order.status}'")
    try:
        refund, was_unshipped = await _execute_order_refund(
            db, order, (req.amount_cents or 0) if req else 0)
    except PaymentError as e:
        raise HTTPException(502, f"refund failed: {e}")
    await db.commit()
    return {"ok": True, "status": order.status,
            "refund_id": refund.get("id", ""),
            "refunded_cents": order.refunded_cents,
            "restocked": was_unshipped}

async def _execute_order_refund(db, order, amount_cents: int = 0,
                                restock: bool = True, *,
                                goods_cents: int | None = None
                                ) -> tuple[dict, bool]:
    """共享退款执行：Stripe 退款 + 订单状态流转 + 未发货回补库存。

    amount_cents > 0 且小于订单总额时为部分退款：订单保留原状态并累计已退金额，
    不置 refunded、不回补库存（货通常已发出）；全额退款才走 refunded。
    restock=False 用于退货流程——库存已在仓库确认收货时补过，
    这里再补一次会虚增库存。
    goods_cents：本次退款里属于商品净额的部分，用于分账冲回；调用方知道
    构成就传（RMA 退的是纯商品价），不传则按订单总额比例分摊。
    管理端直接退款与售后审批通过共用；失败抛 PaymentError。"""
    from MAPstore.backend.platform_services.payment import get_payment_provider
    # B6-2 / B6-5：按订单落的通道列路由。选路加载该通道密钥；停用也不换家。
    # 存量旧单（payment_provider 为空）按前缀兜底推断——判据与迁移 0090 的回填
    # 同一套。未知/未接入的通道拿到的是 stub（provider=="stub"），仍走
    # 原来的 400，文案不变。
    pay_id = order.payment_ref or order.waffo_order_id or ""
    provider_name = order.payment_provider or (
        "stripe" if pay_id.startswith("pi_") else "")
    provider = await get_payment_provider(db, provider_name)
    if not pay_id or provider.provider == "stub":
        raise HTTPException(400, "payment channel does not support online refund")
    already = getattr(order, "refunded_cents", 0) or 0
    remaining = order.total_cents - already
    if remaining <= 0:
        raise HTTPException(409, "order already fully refunded")
    partial = bool(amount_cents and amount_cents < remaining)
    if amount_cents and amount_cents > remaining:
        raise HTTPException(400, "refund amount exceeds refundable balance")
    refund = await provider.refund(
        pay_id, amount_cents=amount_cents if partial else 0)
    # 「有没有未发货的部分要回补」不能再用状态判断：B2-3 起 partially_shipped
    # 真实存在，按状态判会把「发了一半」当成「全发了」，未发的那部分就再也补
    # 不回库存。改由行级量说话。
    from MAPstore.services.shop_order.api import _unshipped_units
    was_unshipped = await _unshipped_units(db, order) > 0
    this_refund = amount_cents if partial else remaining
    order.refunded_cents = already + this_refund
    # 退税台账（B3-7）：这笔退款让平台少欠税务机关多少。与 refunded_cents 同
    # 事务写，两者必须同生共死——只退钱不记税，申报时就冲不掉这笔销项税。
    # 上限是订单代收的税额：多次部分退各自舍入，累加可能溢出一两分。
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents
    tax_room = max(0, int(order.tax_cents or 0)
                   - int(order.refunded_tax_cents or 0))
    order.refunded_tax_cents = int(order.refunded_tax_cents or 0) + min(
        tax_room, creditable_tax_cents(order, this_refund,
                                       goods_cents=goods_cents))
    # 商家分账冲回：按累计已退金额幂等，支持多次部分退
    from MAPstore.services.shop_order.api import refund_settlement
    await refund_settlement(db, order, this_refund,
                            event_key=str(order.refunded_cents),
                            goods_cents=goods_cents)
    from MAPstore.services.shop_order import order_statemachine as osm
    if partial:
        # 此前部分退款保持原状态，「已部分退款」在订单上完全不可见——客服只能
        # 靠翻 refunded_cents 才知道退过钱（batchB-plan §3.1）。现在显式标出。
        # 自环不在 ALLOWED 里：第二次部分退款时状态已经是 partially_refunded，
        # 跳过迁移即可，金额由 refunded_cents 累计。
        if order.status != osm.PARTIALLY_REFUNDED:
            try:
                await osm.transition(db, order, osm.PARTIALLY_REFUNDED,
                                     reason="partial refund")
            except (osm.InvalidOrderTransition,
                    osm.StaleOrderTransition) as e:
                raise HTTPException(409, f"order changed concurrently: {e}")
        return refund, False
    try:
        await osm.transition(db, order, osm.REFUNDED, reason="admin refund")
    except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as e:
        # 钱**已经**通过支付通道退出去了。这里绝不能吞掉异常静默返回——
        # 调用方（管理端退款 / RMA 审批）会以为退款没发生。转 409 让人看见：
        # 资金已动、状态未改，需要人工对账。
        raise HTTPException(409, f"order changed concurrently: {e}")
    if was_unshipped and restock:
        from MAPstore.services.shop_order.api import _restock_order
        await _restock_order(db, order)
        return refund, True
    return refund, False


# ---------- 售后退款审批 ----------
@router.get("/refund-requests")
async def list_refund_requests(status: str = "", auth: AuthContext = padm,
                               db=Depends(get_db)):
    q = select(RefundRequest).order_by(
        RefundRequest.created_at.desc()).limit(200)
    if status:
        q = q.where(RefundRequest.status == status)
    rows = (await db.scalars(q)).all()
    out = []
    for rr in rows:
        order = await db.get(Order, rr.order_id)
        user = await db.get(User, rr.user_id)
        out.append({"id": rr.id, "order_id": rr.order_id,
                    "order_no": order.order_no if order else "",
                    "total_cents": order.total_cents if order else 0,
                    "currency": order.currency if order else "",
                    "order_status": order.status if order else "",
                    "buyer_email": user.email if user else "",
                    "reason": rr.reason, "status": rr.status,
                    # 0 表示全额；展示时回落订单总额
                    "amount_cents": (getattr(rr, "amount_cents", 0)
                                     or (order.total_cents if order else 0)),
                    "partial": bool(getattr(rr, "amount_cents", 0)
                                    and order
                                    and rr.amount_cents < order.total_cents),
                    "refund_id": rr.refund_id,
                    "reviewed_at": (rr.reviewed_at.isoformat()
                                    if rr.reviewed_at else None),
                    "created_at": rr.created_at.isoformat()})
    return {"refund_requests": out}


@router.post("/refund-requests/{rr_id}/approve")
async def approve_refund_request(rr_id: str, auth: AuthContext = padm,
                                 db=Depends(get_db)):
    """审批通过：按申请金额走 Stripe 退款（未发货全退时回补库存）并通知买家。"""
    from MAPstore.backend.platform_services.payment import PaymentError
    from MAPstore.services.shop_order import order_statemachine as osm
    rr = await db.get(RefundRequest, rr_id)
    if not rr:
        raise HTTPException(404, "refund request not found")
    if rr.status != "pending":
        raise HTTPException(409, f"request already {rr.status}")
    order = await db.get(Order, rr.order_id)
    if not order or order.status not in osm.REFUNDABLE_STATUSES:
        raise HTTPException(409, "order not refundable")
    try:
        refund, _ = await _execute_order_refund(
            db, order, getattr(rr, "amount_cents", 0) or 0)
    except PaymentError as e:
        raise HTTPException(502, f"refund failed: {e}")
    rr.status = "approved"
    rr.reviewed_by = auth.user_id
    rr.reviewed_at = datetime.utcnow()
    rr.refund_id = refund.get("id", "")
    await db.commit()
    from MAPstore.backend.platform_services.shop_mail import notify_refund_result
    await notify_refund_result(db, order, True)
    return {"ok": True, "status": "approved", "refund_id": rr.refund_id}


@router.post("/refund-requests/{rr_id}/reject")
async def reject_refund_request(rr_id: str, auth: AuthContext = padm,
                                db=Depends(get_db)):
    rr = await db.get(RefundRequest, rr_id)
    if not rr:
        raise HTTPException(404, "refund request not found")
    if rr.status != "pending":
        raise HTTPException(409, f"request already {rr.status}")
    rr.status = "rejected"
    rr.reviewed_by = auth.user_id
    rr.reviewed_at = datetime.utcnow()
    await db.commit()
    order = await db.get(Order, rr.order_id)
    if order:
        from MAPstore.backend.platform_services.shop_mail import notify_refund_result
        await notify_refund_result(db, order, False)
    return {"ok": True, "status": "rejected"}


# ---------- 优惠券 ----------
class CouponIn(BaseModel):
    code: str
    kind: str = "percent"       # percent | fixed
    value: int = 0
    min_subtotal_cents: int = 0
    max_uses: int = 0           # 0 = 不限次
    expires_at: str | None = None  # ISO 格式
    active: bool = True


class CouponPatchIn(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=64)
    kind: str | None = Field(default=None, pattern="^(percent|fixed)$")
    value: int | None = Field(default=None, ge=0)
    min_subtotal_cents: int | None = Field(default=None, ge=0)
    max_uses: int | None = Field(default=None, ge=0)
    expires_at: str | None = None
    active: bool | None = None


def _coupon_public(c) -> dict:
    return {"id": c.id, "code": c.code, "kind": c.kind, "value": c.value,
            "min_subtotal_cents": c.min_subtotal_cents,
            "max_uses": c.max_uses, "used_count": c.used_count,
            "expires_at": c.expires_at.isoformat() if c.expires_at else None,
            "active": c.active}


def _check_coupon_fields(req: CouponIn) -> None:
    code = req.code.strip().upper()
    if not code or len(code) > 64:
        raise HTTPException(422, "invalid coupon code")
    if req.kind not in ("percent", "fixed"):
        raise HTTPException(422, "kind must be percent or fixed")
    if req.kind == "percent" and not 1 <= req.value <= 100:
        raise HTTPException(422, "percent value must be 1-100")
    if req.kind == "fixed" and req.value <= 0:
        raise HTTPException(422, "fixed value must be positive cents")
    if req.min_subtotal_cents < 0 or req.max_uses < 0:
        raise HTTPException(422, "negative fields")


def _parse_expires(v: str | None):
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError:
        raise HTTPException(422, "expires_at must be ISO format")


@router.get("/coupons")
async def list_coupons(auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShopCoupon).order_by(
        ShopCoupon.created_at.desc()).where(ShopCoupon.tenant_id == ptid)
                          .limit(200))).all()
    return {"coupons": [_coupon_public(c) for c in rows]}


@router.post("/coupons")
async def create_coupon(req: CouponIn, auth: AuthContext = padm,
                        db=Depends(get_db)):
    _check_coupon_fields(req)
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    code = req.code.strip().upper()
    dup = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.tenant_id == ptid, ShopCoupon.code == code))
    if dup:
        raise HTTPException(409, f"coupon code exists: {code}")
    c = ShopCoupon(tenant_id=ptid, code=code, kind=req.kind, value=req.value,
                   min_subtotal_cents=req.min_subtotal_cents,
                   max_uses=req.max_uses, active=req.active,
                   expires_at=_parse_expires(req.expires_at))
    db.add(c)
    await db.commit()
    return _coupon_public(c)


@router.put("/coupons/{coupon_id}")
async def update_coupon(coupon_id: str, req: CouponPatchIn,
                        auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == ptid))
    if not c:
        raise HTTPException(404, "coupon not found")
    data = req.model_dump(exclude_none=True)
    if data:
        # 以变更后的合并值做既有校验（code 大写化 / kind / value 范围）
        merged = CouponIn(
            code=str(data.get("code", c.code)),
            kind=str(data.get("kind", c.kind)),
            value=int(data.get("value", c.value)),
            min_subtotal_cents=int(data.get("min_subtotal_cents",
                                            c.min_subtotal_cents)),
            max_uses=int(data.get("max_uses", c.max_uses)),
            expires_at=data.get("expires_at",
                                c.expires_at.isoformat()
                                if c.expires_at else None),
            active=bool(data.get("active", c.active)),
        )
        _check_coupon_fields(merged)
        if "code" in data:
            code = str(data["code"]).strip().upper()
            dup = await db.scalar(select(ShopCoupon).where(
                ShopCoupon.tenant_id == ptid, ShopCoupon.code == code,
                ShopCoupon.id != coupon_id))
            if dup:
                raise HTTPException(409, f"coupon code exists: {code}")
            c.code = code
        for k in ("kind", "value", "min_subtotal_cents", "max_uses",
                  "active"):
            if k in data:
                setattr(c, k, data[k])
        if "expires_at" in data:
            c.expires_at = _parse_expires(data["expires_at"])
    await db.commit()
    return _coupon_public(c)


@router.delete("/coupons/{coupon_id}")
async def delete_coupon(coupon_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == ptid))
    if not c:
        raise HTTPException(404, "coupon not found")
    await db.delete(c)
    await db.commit()
    return {"ok": True}


@router.get("/coupons/{coupon_id}/usages")
async def coupon_usages(coupon_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    """优惠券使用明细：按 code 反查用券订单（排除已取消）。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == ptid))
    if not c:
        raise HTTPException(404, "coupon not found")
    rows = (await db.scalars(select(Order).where(
        Order.coupon_code == c.code,
        Order.status != "cancelled").order_by(
        Order.created_at.desc()).limit(200))).all()
    user_map = {u.id: u for u in (await db.scalars(select(User).where(
        User.id.in_({o.user_id for o in rows})))).all()} if rows else {}
    out = []
    for o in rows:
        buyer = user_map.get(o.user_id)
        out.append({"order_no": o.order_no, "status": o.status,
                    "total_cents": o.total_cents,
                    "discount_cents": o.discount_cents,
                    "currency": o.currency,
                    # 访客订单没有账号，联系方式取下单时填的邮箱
                    "buyer_email": (buyer.email if buyer else "")
                                   or (getattr(o, "guest_email", "") or ""),
                    "is_guest": not o.user_id,
                    "created_at": o.created_at.isoformat()})
    return {"code": c.code, "usages": out}


# ---------- 商品图片上传（存 DB，容器重建不丢图） ----------
_IMAGE_MIME = {"image/png": ".png", "image/jpeg": ".jpg",
               "image/webp": ".webp", "image/gif": ".gif"}
_IMAGE_MAX = 2 * 1024 * 1024


@router.post("/products/upload-image")
async def upload_product_image(file: UploadFile,
                               auth: AuthContext = padm, db=Depends(get_db)):
    data = await file.read()
    if len(data) > _IMAGE_MAX:
        raise HTTPException(413, "image too large (max 2MB)")
    mime = (file.content_type or "").split(";")[0].strip().lower()
    if mime not in _IMAGE_MIME:
        raise HTTPException(
            415, "only png/jpeg/webp/gif images are supported")
    img = ShopImage(mime=mime, size=len(data), data=data)
    db.add(img)
    await db.commit()
    return {"id": img.id, "url": f"/v1/shop/images/{img.id}"}


@router.get("/shipments/{shipment_id}/tracking")
async def shipment_tracking(shipment_id: str, auth: AuthContext = padm,
                            db=Depends(get_db)):
    shipment = await db.get(Shipment, shipment_id)
    if not shipment:
        raise HTTPException(404, "shipment not found")
    events = (await db.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id)
        .order_by(TrackingEvent.occurred_at.desc()))).all()
    return {"carrier": shipment.carrier or "", "tracking_no": shipment.tracking_no or "",
            "status": shipment.status or "",
            "track17_registered": bool(shipment.track17_registered),
            "shipped_at": (shipment.shipped_at.isoformat()
                           if shipment.shipped_at else None),
            "delivered_at": (shipment.delivered_at.isoformat()
                             if shipment.delivered_at else None),
            "events": [{"occurred_at": (e.occurred_at.isoformat()
                                        if e.occurred_at else None),
                        "location": e.location or "",
                        "description": e.description or ""}
                       for e in events]}


# ---------- 商家店铺入驻审核（Shopify 式多商家） ----------
def _shop_admin_public(s) -> dict:
    return {"id": s.id, "tenant_id": s.tenant_id,
            "store_name": s.store_name, "store_slug": s.store_slug,
            "store_logo": s.store_logo, "description": s.description,
            "status": s.status, "commission_rate_bps": s.commission_rate_bps,
            "contact_email": s.contact_email,
            "created_at": s.created_at.isoformat(),
            "updated_at": s.updated_at.isoformat()}


class ShopAdminIn(BaseModel):
    store_name: str = ""
    store_slug: str = ""
    description: str = ""
    contact_email: str = ""
    commission_rate_bps: int = Field(default=0, ge=0, le=10000)


@router.get("/shops")
async def admin_list_shops(status: str = "", keyword: str = "",
                           page: int = Query(1, ge=1),
                           page_size: int = Query(50, ge=1, le=200),
                           auth: AuthContext = padm, db=Depends(get_db)):
    """商家店铺列表（含入驻申请），按状态/关键词过滤。"""
    stmt = select(SellerShop)
    if status:
        stmt = stmt.where(SellerShop.status == status)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(
            SellerShop.store_name.ilike(like),
            SellerShop.store_slug.ilike(like),
            SellerShop.tenant_id.ilike(like)))
    total = await db.scalar(select(func.count()).select_from(
        stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(SellerShop.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "shops": [_shop_admin_public(s) for s in rows]}


@router.put("/shops/{tenant_id}")
async def admin_update_shop(tenant_id: str, body: ShopAdminIn,
                            auth: AuthContext = padm, db=Depends(get_db)):
    """更新店铺信息与平台抽成；拒绝触碰平台默认店铺。"""
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.store_slug == "platform":
        raise HTTPException(400, "platform shop is managed by system")
    if body.store_name.strip():
        shop.store_name = body.store_name.strip()
    if body.store_slug.strip():
        slug = body.store_slug.strip().lower()
        dup = await db.scalar(select(SellerShop).where(
            SellerShop.store_slug == slug, SellerShop.id != shop.id))
        if dup:
            raise HTTPException(409, "store_slug already taken")
        shop.store_slug = slug
    shop.description = body.description
    shop.contact_email = body.contact_email.strip()
    if body.commission_rate_bps >= 0:
        shop.commission_rate_bps = body.commission_rate_bps
    await db.commit()
    return {"ok": True, "tenant_id": tenant_id}


@router.post("/shops/{tenant_id}/approve")
async def admin_approve_shop(tenant_id: str,
                             auth: AuthContext = padm, db=Depends(get_db)):
    """审核通过 → 开店（apply/approved/suspended/rejected → active）。"""
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.status not in ("apply", "approved", "suspended", "rejected"):
        raise HTTPException(409, f"cannot approve shop in {shop.status}")
    shop.status = "active"
    await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return {"ok": True, "tenant_id": tenant_id, "status": "active"}


@router.post("/shops/{tenant_id}/reject")
async def admin_reject_shop(tenant_id: str,
                            auth: AuthContext = padm, db=Depends(get_db)):
    """拒绝入驻：状态置 rejected 保留记录（留痕，商家可重新申请）。"""
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.status == "active":
        raise HTTPException(409, "cannot reject an active shop")
    shop.status = "rejected"
    await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return {"ok": True, "tenant_id": tenant_id}


@router.post("/shops/{tenant_id}/suspend")
async def admin_suspend_shop(tenant_id: str,
                             auth: AuthContext = padm, db=Depends(get_db)):
    """冻结店铺：商品前台不可见、不可购。"""
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.store_slug == "platform":
        raise HTTPException(400, "platform shop is managed by system")
    shop.status = "suspended"
    await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return {"ok": True, "tenant_id": tenant_id, "status": "suspended"}


@router.post("/shops/{tenant_id}/resume")
async def admin_resume_shop(tenant_id: str,
                            auth: AuthContext = padm, db=Depends(get_db)):
    """解冻店铺：恢复营业。"""
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.status != "suspended":
        raise HTTPException(409, "shop is not suspended")
    shop.status = "active"
    await db.commit()
    from MAPstore.services.shop_common import invalidate_shop_id_cache
    await invalidate_shop_id_cache()
    return {"ok": True, "tenant_id": tenant_id, "status": "active"}


# ---------- 商家结算与提现（平台侧） ----------
def _payout_admin(p) -> dict:
    return {"id": p.id, "tenant_id": p.tenant_id,
            "amount_cents": p.amount_cents, "currency": p.currency,
            "status": p.status, "method": p.method,
            "account_info": p.account_info, "seller_note": p.seller_note,
            "admin_note": p.admin_note, "external_ref": p.external_ref,
            "created_at": p.created_at.isoformat(),
            "settled_at": p.settled_at.isoformat() if p.settled_at else None}


class PayoutSettleIn(BaseModel):
    approve: bool = True
    admin_note: str = Field(default="", max_length=255)


@router.get("/shops/{tenant_id}/settlement")
async def admin_shop_settlement(tenant_id: str,
                                auth: AuthContext = padm, db=Depends(get_db)):
    """单个商家的结算总览（余额/销售/抽成/退款/提现）+ 最近流水。"""
    from MAPstore.backend.platform_services.shop_settlement import seller_balance
    summary = await seller_balance(db, tenant_id)
    rows = (await db.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == tenant_id)
        .order_by(SellerLedgerEntry.created_at.desc()).limit(50))).all()
    return {**summary, "tenant_id": tenant_id,
            "recent": [{"id": e.id, "entry_type": e.entry_type,
                        "order_no": e.order_no,
                        "amount_cents": e.amount_cents, "memo": e.memo,
                        "created_at": e.created_at.isoformat()}
                       for e in rows]}


@router.get("/payouts")
async def admin_list_payouts(status: str = "", tenant_id: str = "",
                             page: int = Query(1, ge=1),
                             page_size: int = Query(50, ge=1, le=200),
                             auth: AuthContext = padm, db=Depends(get_db)):
    """全平台提现单（默认按申请时间倒序），可按状态/商家过滤。"""
    stmt = select(SellerPayout)
    if status:
        stmt = stmt.where(SellerPayout.status == status)
    if tenant_id:
        stmt = stmt.where(SellerPayout.tenant_id == tenant_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(SellerPayout.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    shops = {s.tenant_id: s.store_name for s in (await db.scalars(
        select(SellerShop))).all()}
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "payouts": [{**_payout_admin(p),
                         "store_name": shops.get(p.tenant_id, "")}
                        for p in rows]}


@router.post("/payouts/{payout_id}/settle")
async def admin_settle_payout(payout_id: str, body: PayoutSettleIn,
                              auth: AuthContext = padm, db=Depends(get_db)):
    """打款确认（approve=true）或驳回（approve=false，冻结金额退回台账）。"""
    from MAPstore.backend.platform_services.shop_settlement import settle_payout
    payout = await db.get(SellerPayout, payout_id)
    if not payout:
        raise HTTPException(404, "payout not found")
    await settle_payout(db, payout, body.approve, body.admin_note)
    await db.commit()
    return {"ok": True, "payout": _payout_admin(payout)}


def _map_webhook_event(provider: str, evt: dict) -> tuple[str | None, str | None]:
    """把支付机构事件映射为 (external_ref, status)。"""
    if provider == "stripe":
        t = evt.get("type", "")
        obj = (evt.get("data") or {}).get("object") or {}
        ref = obj.get("id")
        if t == "payout.paid":
            return ref, "paid"
        if t in ("payout.failed", "payout.canceled"):
            return ref, "failed"
        return None, None
    # wise / paypal：事件体已含 {external_ref, status}
    return evt.get("external_ref"), evt.get("status")


@router.post("/payouts/webhook")
async def platform_payout_webhook(request: Request, db=Depends(get_db)):
    """支付机构异步回调：按 external_ref 回写提现单状态（paid/failed）。

    沙箱(PAYOUT_SANDBOX=True)下接受测试事件 JSON {provider, external_ref, status}，
    不验签，便于本机/CI 联调；生产(PAYOUT_SANDBOX=False)下按 provider 验签
    （Stripe 用 Stripe-Signature、Wise 用 X-Signature-SHA256 HMAC），
    验签失败或无法映射则 400。该端点为公开回调，安全由签名保证。
    """
    from MAPstore.backend.platform_services.payout_gateway import gateway_for_provider
    from MAPstore.backend.platform_services.shop_settlement import apply_payout_webhook

    raw = await request.body()
    provider = (request.headers.get("X-Payout-Provider")
                or request.query_params.get("provider") or "").lower()
    if settings.PAYOUT_SANDBOX:
        try:
            evt = json.loads(raw or b"{}")
        except Exception:
            raise HTTPException(400, "invalid json")
        external_ref = evt.get("external_ref")
        status = evt.get("status")
    else:
        signature = (request.headers.get("Stripe-Signature")
                     or request.headers.get("X-Signature-SHA256") or "")
        gw = gateway_for_provider(provider)
        evt = gw.verify_webhook(raw, signature)
        if evt is None:
            raise HTTPException(400, "webhook verify failed")
        external_ref, status = _map_webhook_event(provider, evt)
        if not external_ref:
            return {"ok": True, "ignored": True}
    if not external_ref or status not in ("paid", "failed", "rejected"):
        raise HTTPException(400, "missing external_ref or invalid status")
    updated = await apply_payout_webhook(
        db, external_ref, status, note=f"{provider} webhook")
    await db.commit()
    return {"ok": True, "updated": bool(updated)}


# ==========================================================================
# 店铺内容与营销（前台 /journal、订阅、推荐有礼的运营面）
# ==========================================================================
class BlogPostIn(BaseModel):
    slug: str = Field(min_length=1, max_length=128,
                      pattern=r"^[a-z0-9][a-z0-9\-]*$")
    title: str = Field(min_length=1, max_length=255)
    excerpt: str = Field("", max_length=2000)
    body: str = Field("", max_length=200_000)
    cover_url: str = Field("", max_length=512)
    author: str = Field("", max_length=64)
    tag: str = Field("", max_length=64)
    titles: dict | None = None
    excerpts: dict | None = None
    bodies: dict | None = None
    status: str = Field("draft", pattern="^(draft|published)$")


def _blog_admin(p: ShopBlogPost) -> dict:
    return {"id": p.id, "slug": p.slug, "title": p.title,
            "excerpt": p.excerpt, "body": p.body, "cover_url": p.cover_url,
            "author": p.author, "tag": p.tag, "status": p.status,
            "titles": p.titles or {}, "excerpts": p.excerpts or {},
            "bodies": p.bodies or {},
            "published_at": p.published_at.isoformat()
            if p.published_at else None,
            "created_at": p.created_at.isoformat(),
            "updated_at": p.updated_at.isoformat()}


async def _blog_post_or_404(db, post_id: str, ptid: str) -> ShopBlogPost:
    p = await db.get(ShopBlogPost, post_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "post not found")
    return p


@router.get("/shop/blog")
async def admin_list_blog_posts(status: str | None = Query(None),
                                auth: AuthContext = padm,
                                db=Depends(get_db)):
    """文章列表（含草稿）：运营面看得到未发布的稿子，前台看不到。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    stmt = select(ShopBlogPost).where(ShopBlogPost.tenant_id == ptid)
    if status:
        stmt = stmt.where(ShopBlogPost.status == status)
    rows = (await db.scalars(
        stmt.order_by(ShopBlogPost.created_at.desc()))).all()
    return {"posts": [_blog_admin(p) for p in rows]}


@router.post("/shop/blog")
async def admin_create_blog_post(req: BlogPostIn, auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    dup = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.tenant_id == ptid, ShopBlogPost.slug == req.slug))
    if dup:
        raise HTTPException(409, f"slug already exists: {req.slug}")
    data = req.model_dump(exclude_none=True)
    post = ShopBlogPost(tenant_id=ptid, **data)
    # published_at 是前台的排序键，发布时才落时间戳；草稿留空
    if post.status == "published":
        post.published_at = datetime.utcnow()
    db.add(post)
    await db.commit()
    return _blog_admin(post)


@router.put("/shop/blog/{post_id}")
async def admin_update_blog_post(post_id: str, req: BlogPostIn,
                                 auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    post = await _blog_post_or_404(db, post_id, ptid)
    if req.slug != post.slug:
        dup = await db.scalar(select(ShopBlogPost).where(
            ShopBlogPost.tenant_id == ptid, ShopBlogPost.slug == req.slug,
            ShopBlogPost.id != post_id))
        if dup:
            raise HTTPException(409, f"slug already exists: {req.slug}")
    was_published = post.status == "published"
    for k, v in req.model_dump(exclude_none=True).items():
        setattr(post, k, v)
    # 首次发布补时间戳；已发布的重新编辑不刷新，否则文章会被顶到列表最前
    if post.status == "published" and not was_published:
        post.published_at = datetime.utcnow()
    await db.commit()
    return _blog_admin(post)


@router.delete("/shop/blog/{post_id}")
async def admin_delete_blog_post(post_id: str, auth: AuthContext = padm,
                                 db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    post = await _blog_post_or_404(db, post_id, ptid)
    await db.delete(post)
    await db.commit()
    return {"ok": True}


@router.get("/shop/newsletter")
async def admin_list_subscribers(status: str | None = Query(None),
                                 limit: int = Query(200, ge=1, le=1000),
                                 auth: AuthContext = padm,
                                 db=Depends(get_db)):
    """订阅名单：导出发信名单与看增长用。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    stmt = select(ShopNewsletterSubscriber).where(
        ShopNewsletterSubscriber.tenant_id == ptid)
    if status:
        stmt = stmt.where(ShopNewsletterSubscriber.status == status)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(
        stmt.order_by(ShopNewsletterSubscriber.created_at.desc())
        .limit(limit))).all()
    return {"total": total, "subscribers": [
        {"id": r.id, "email": r.email, "lang": r.lang, "source": r.source,
         "status": r.status, "created_at": r.created_at.isoformat()}
        for r in rows]}


@router.get("/shop/referrals")
async def admin_list_referrals(status: str | None = Query(None),
                               limit: int = Query(200, ge=1, le=1000),
                               auth: AuthContext = padm,
                               db=Depends(get_db)):
    """推荐有礼登记：核对奖励发放用。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    stmt = select(ShopReferral).where(ShopReferral.tenant_id == ptid)
    if status:
        stmt = stmt.where(ShopReferral.status == status)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(ShopReferral.created_at.desc())
                             .limit(limit))).all()
    return {"total": total, "referrals": [
        {"id": r.id, "email": r.email, "friend_email": r.friend_email,
         "code": r.code, "status": r.status,
         "created_at": r.created_at.isoformat()} for r in rows]}


# ---------- 平台内容实体（banner / 公告 / CMS 页） ----------
class ContentIn(BaseModel):
    content_type: Literal["banner", "announcement", "cms_page"]
    handle: str = ""
    titles: dict = Field(default_factory=dict)
    bodies: dict = Field(default_factory=dict)
    image_url: str = ""
    link_url: str = ""
    sort_order: int = Field(0, ge=0)
    active: bool = True
    start_at: str | None = None
    end_at: str | None = None


class ContentPatchIn(ContentIn):
    content_type: Literal["banner", "announcement", "cms_page"] | None = None


def _content_admin(c: PlatformContent) -> dict:
    return {"id": c.id, "content_type": c.content_type, "handle": c.handle,
            "titles": c.titles or {}, "bodies": c.bodies or {},
            "image_url": c.image_url, "link_url": c.link_url,
            "sort_order": c.sort_order, "active": c.active,
            "start_at": c.start_at.isoformat() if c.start_at else None,
            "end_at": c.end_at.isoformat() if c.end_at else None,
            "created_at": c.created_at.isoformat(),
            "updated_at": c.updated_at.isoformat()}


def _parse_content_window(start_at: str | None,
                          end_at: str | None) -> tuple[datetime | None,
                                                       datetime | None]:
    """ISO 字符串 → 入库 datetime（naive）；空串/None → None。"""
    def _p(v: str | None):
        if not v:
            return None
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(
                tzinfo=None)
        except ValueError:
            raise HTTPException(422, f"invalid datetime: {v}")
    return _p(start_at), _p(end_at)


@router.get("/content")
async def admin_list_content(type: str = "", active: bool | None = None,
                             auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    q = select(PlatformContent).where(PlatformContent.tenant_id == ptid)
    if type:
        q = q.where(PlatformContent.content_type == type)
    if active is not None:
        q = q.where(PlatformContent.active.is_(active))
    rows = (await db.scalars(q.order_by(PlatformContent.sort_order,
                                        PlatformContent.created_at.desc()))).all()
    return {"items": [_content_admin(c) for c in rows]}


@router.post("/content")
async def admin_create_content(req: ContentIn,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    data = req.model_dump(exclude_none=True)
    data["start_at"], data["end_at"] = _parse_content_window(
        data.get("start_at"), data.get("end_at"))
    c = PlatformContent(tenant_id=ptid, **data)
    db.add(c)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _content_admin(c)


@router.put("/content/{content_id}")
async def admin_update_content(content_id: str, req: ContentPatchIn,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.get(PlatformContent, content_id)
    if not c or c.tenant_id != ptid:
        raise HTTPException(404, "content not found")
    data = req.model_dump(exclude_unset=True)
    if "start_at" in data or "end_at" in data:
        s, e = _parse_content_window(data.get("start_at"),
                                     data.get("end_at"))
        if "start_at" in data:
            data["start_at"] = s
        if "end_at" in data:
            data["end_at"] = e
    for k, v in data.items():
        setattr(c, k, v)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _content_admin(c)


@router.delete("/content/{content_id}")
async def admin_delete_content(content_id: str,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.get(PlatformContent, content_id)
    if not c or c.tenant_id != ptid:
        raise HTTPException(404, "content not found")
    await db.delete(c)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return {"ok": True}
