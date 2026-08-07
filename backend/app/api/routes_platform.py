"""平台管理 API：仅平台管理员（JWT padm）可用，跨租户全平台视角。

覆盖：总览指标、租户管理（查看/暂停/恢复/改套餐）、用户管理
（查看/禁用/启用/授予平台管理员）、跨租户运行审计、跨租户风控事件。"""
import json
import logging
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, func, or_, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import AuthContext, require_platform_admin
from app.config import settings
from app.domain.models import (BillingAccount, FxRate, Order, OrderItem, Product,
                               OpsAutomationRun, ProductZonePrice,
                               PurchaseOrder, PurchaseOrderLine,
                               RefundRequest, RiskIncident, Run, RunStatus,
                               Shipment, ShippingZone, ShopCoupon, ShopFunnelEvent,
                               ShopImage,
                               ProductReview, ProductVariant,
                               ReturnRequest, ShopCategory, TaxRule,
                               Tenant,
                               TenantMember, TrackingEvent,
                               UsageRecord, User)
from app.infra.db import get_db
from app.infra.redis_client import get_redis
from app.platform_services.billing import BillingService
from app.platform_services.carriers import (
    RegistrationResult, get_carrier_adapter)

log = logging.getLogger("api.platform")
router = APIRouter(prefix="/v1/platform", tags=["platform"])
padm = Depends(require_platform_admin)


# ---------- 总览 ----------
@router.get("/overview")
async def overview(tenant_id: str = "", by_tenant: int = 0,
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

    paid_statuses = ["paid", "shipped", "delivered"]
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
    pending_ship = await db.scalar(select(func.count()).select_from(Order)
                                   .where(*_order_scope(
                                       Order.status == "paid")))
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
    return {"id": p.id, "name": p.name, "description": p.description,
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


class ProductBatchItem(BaseModel):
    product_id: str
    data: dict


class ProductBatchIn(BaseModel):
    items: list[ProductBatchItem] = Field(min_length=1, max_length=500)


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
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(Product).where(Product.tenant_id == ptid)
                             .order_by(Product.created_at.desc()))).all()
    return {"products": [_product_public(p) for p in rows],
            "low_stock_threshold": settings.SHOP_LOW_STOCK_THRESHOLD}


@router.post("/products")
async def create_product(req: ProductIn, auth: AuthContext = padm,
                         db=Depends(get_db)):
    _validate_product_compliance(req)
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = Product(tenant_id=ptid, **req.model_dump())
    db.add(p)
    await db.commit()
    return _product_public(p)


@router.post("/products/batch")
async def update_products_batch(req: ProductBatchIn,
                                auth: AuthContext = padm,
                                db=Depends(get_db)):
    """一次提交多条商品更新，逐条返回结果，失败项不影响其他项。"""
    from services.shop_common import platform_tenant_id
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
            for key, value in product_req.model_dump().items():
                setattr(product, key, value)
            results.append({"product_id": item.product_id, "ok": True,
                            "product": _product_public(product)})
        except (HTTPException, ValueError) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            results.append({"product_id": item.product_id, "ok": False,
                            "error": detail})
    await db.commit()
    return {"results": results}


@router.put("/products/{product_id}")
async def update_product(product_id: str, req: ProductIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    _validate_product_compliance(req)
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    for k, v in req.model_dump().items():
        setattr(p, k, v)
    await db.commit()
    return _product_public(p)


@router.delete("/products/{product_id}")
async def delete_product(product_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    p = await db.get(Product, product_id)
    if not p:
        raise HTTPException(404, "product not found")
    # 先清规格，避免外键悬挂；历史订单持快照，删商品不影响已成交订单
    for v in (await db.scalars(select(ProductVariant).where(
            ProductVariant.product_id == product_id))).all():
        await db.delete(v)
    await db.delete(p)
    await db.commit()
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
    from app.platform_services.shop_rma import (InvalidReturnTransition,
                                                ensure_transition)
    try:
        ensure_transition(current, target)
    except InvalidReturnTransition as e:
        raise HTTPException(409, str(e))


@router.post("/returns/{return_id}/approve")
async def approve_return(return_id: str, req: ReturnApproveIn,
                         auth: AuthContext = padm, db=Depends(get_db)):
    """批准退货：下发退货地址与 RMA 号，等买家寄回。此时不退款、不动库存。"""
    from app.platform_services.shop_rma import APPROVED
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
    from app.platform_services.shop_rma import REJECTED
    r = await _get_return(db, return_id)
    _guard_transition(r.status, REJECTED)
    r.status = REJECTED
    r.note = req.note.strip()
    r.reviewed_by = auth.user_id
    await db.commit()
    return _return_admin(r)


@router.post("/returns/{return_id}/receive")
async def receive_return(return_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """仓库确认收到退货：此时才回补库存（钱与货必须都到位才动库存）。"""
    from app.platform_services.shop_rma import RECEIVED
    r = await _get_return(db, return_id)
    _guard_transition(r.status, RECEIVED)
    r.status = RECEIVED
    r.received_at = datetime.utcnow()
    restocked = 0
    if r.restock:
        restocked = await _restock_return_items(db, r)
    await db.commit()
    return {**_return_admin(r), "restocked_units": restocked}


async def _restock_return_items(db, r: ReturnRequest) -> int:
    """按退货明细回补库存，有规格补到 SKU，无规格补到商品主档。"""
    total = 0
    for line in (r.items or []):
        item = await db.get(OrderItem, line.get("order_item_id") or "")
        if not item:
            continue
        qty = int(line.get("qty") or 0)
        if qty <= 0:
            continue
        vid = getattr(item, "variant_id", "") or ""
        model, rid = (ProductVariant, vid) if vid else (Product,
                                                        item.product_id)
        await db.execute(update(model).where(model.id == rid)
                         .values(stock=model.stock + qty))
        total += qty
    return total


@router.post("/returns/{return_id}/refund")
async def refund_return(return_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    """收货后执行退款，完成整条退货闭环。"""
    from app.platform_services.shop_rma import REFUNDED
    from app.platform_services.stripe_shop import StripeShopError
    r = await _get_return(db, return_id)
    _guard_transition(r.status, REFUNDED)
    order = await db.get(Order, r.order_id)
    if not order:
        raise HTTPException(404, "order not found")
    try:
        # 退货已收到，库存在 receive 阶段回补过，这里只走退款
        refund, _ = await _execute_order_refund(db, order,
                                                r.refund_amount_cents,
                                                restock=False)
    except StripeShopError as e:
        raise HTTPException(502, f"refund failed: {e}")
    r.status = REFUNDED
    r.refund_id = refund.get("id", "")
    r.refunded_at = datetime.utcnow()
    await db.commit()
    return {**_return_admin(r), "refunded_cents": order.refunded_cents}


# ---------- 商品分类 ----------
class CategoryIn(BaseModel):
    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field("", max_length=1000)
    parent_id: str = ""
    sort_order: int = 0
    active: bool = True


def _category_admin(c: ShopCategory) -> dict:
    return {"id": c.id, "slug": c.slug, "name": c.name,
            "description": c.description, "parent_id": c.parent_id,
            "sort_order": c.sort_order, "active": c.active}


@router.get("/categories")
async def admin_list_categories(auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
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
    from services.shop_common import platform_tenant_id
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
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id == ptid))).all()
    return {"zones": [_zone_public(z) for z in rows]}


@router.post("/shipping-zones")
async def create_zone(req: ZoneIn, auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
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
    from app.platform_services.shop_tax import INCOTERMS
    data = req.model_dump()
    data["country"] = (data["country"] or "").strip().upper()
    if data["incoterm"] not in INCOTERMS:
        raise HTTPException(400, f"incoterm must be one of {list(INCOTERMS)}")
    if data["kind"] not in ("vat", "gst", "sales_tax"):
        raise HTTPException(400, "kind must be vat / gst / sales_tax")
    return data


@router.get("/tax-rules")
async def list_tax_rules(auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(TaxRule).where(
        TaxRule.tenant_id == ptid).order_by(TaxRule.country))).all()
    return {"tax_rules": [_tax_rule_public(r) for r in rows]}


@router.post("/tax-rules")
async def create_tax_rule(req: TaxRuleIn, auth: AuthContext = padm,
                          db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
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


async def _batch_order_context(db, orders: list):
    """订单列表页/导出共用：一次性批量加载订单行、买家、运单，消除 N+1。

    返回 (items_by_order, user_by_id, shipment_by_order)。"""
    items_by_order: dict[str, list] = {}
    user_by_id: dict[str, User] = {}
    shipment_by_order: dict[str, Shipment] = {}
    if not orders:
        return items_by_order, user_by_id, shipment_by_order
    order_ids = [o.id for o in orders]
    for it in (await db.scalars(select(OrderItem).where(
            OrderItem.order_id.in_(order_ids)))).all():
        items_by_order.setdefault(it.order_id, []).append(it)
    user_by_id = {u.id: u for u in (await db.scalars(select(User).where(
        User.id.in_({o.user_id for o in orders})))).all()}
    shipment_by_order = {s.order_id: s for s in (await db.scalars(
        select(Shipment).where(Shipment.order_id.in_(order_ids)))).all()}
    return items_by_order, user_by_id, shipment_by_order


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
        shipment = shipment_map.get(o.id)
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
                    "shipment": None if not shipment else {
                        "id": shipment.id, "carrier": shipment.carrier,
                        "tracking_no": shipment.tracking_no,
                        "status": shipment.status},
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
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "order not found")
    if order.status != "paid":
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
    if order.status != "paid":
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
    order.status = "shipped"
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "already shipped")
    from app.platform_services.shop_mail import notify_shipped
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
    from app.platform_services.stripe_shop import StripeShopError
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "order not found")
    if order.status not in ("paid", "shipped", "delivered"):
        raise HTTPException(
            409, f"order not refundable in status '{order.status}'")
    try:
        refund, was_unshipped = await _execute_order_refund(
            db, order, (req.amount_cents or 0) if req else 0)
    except StripeShopError as e:
        raise HTTPException(502, f"refund failed: {e}")
    await db.commit()
    return {"ok": True, "status": order.status,
            "refund_id": refund.get("id", ""),
            "refunded_cents": order.refunded_cents,
            "restocked": was_unshipped}

async def _execute_order_refund(db, order, amount_cents: int = 0,
                                restock: bool = True) -> tuple[dict, bool]:
    """共享退款执行：Stripe 退款 + 订单状态流转 + 未发货回补库存。

    amount_cents > 0 且小于订单总额时为部分退款：订单保留原状态并累计已退金额，
    不置 refunded、不回补库存（货通常已发出）；全额退款才走 refunded。
    restock=False 用于退货流程——库存已在仓库确认收货时补过，
    这里再补一次会虚增库存。
    管理端直接退款与售后审批通过共用；失败抛 StripeShopError。"""
    from app.platform_services.stripe_shop import (StripeShopClient,
                                                   StripeShopError)
    pay_id = order.waffo_order_id or ""  # Stripe 通道存 pi_*
    if not pay_id.startswith("pi_"):
        raise HTTPException(400, "payment channel does not support online refund")
    already = getattr(order, "refunded_cents", 0) or 0
    remaining = order.total_cents - already
    if remaining <= 0:
        raise HTTPException(409, "order already fully refunded")
    partial = bool(amount_cents and amount_cents < remaining)
    if amount_cents and amount_cents > remaining:
        raise HTTPException(400, "refund amount exceeds refundable balance")
    try:
        refund = await StripeShopClient().create_refund(
            pay_id, amount_cents=amount_cents if partial else 0)
    except StripeShopError:
        raise
    was_unshipped = order.status == "paid"
    order.refunded_cents = already + (amount_cents if partial else remaining)
    if partial:
        return refund, False
    order.status = "refunded"
    if was_unshipped and restock:
        from services.shop_order.api import _restock_order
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
    from app.platform_services.stripe_shop import StripeShopError
    rr = await db.get(RefundRequest, rr_id)
    if not rr:
        raise HTTPException(404, "refund request not found")
    if rr.status != "pending":
        raise HTTPException(409, f"request already {rr.status}")
    order = await db.get(Order, rr.order_id)
    if not order or order.status not in ("paid", "shipped", "delivered"):
        raise HTTPException(409, "order not refundable")
    try:
        refund, _ = await _execute_order_refund(
            db, order, getattr(rr, "amount_cents", 0) or 0)
    except StripeShopError as e:
        raise HTTPException(502, f"refund failed: {e}")
    rr.status = "approved"
    rr.reviewed_by = auth.user_id
    rr.reviewed_at = datetime.utcnow()
    rr.refund_id = refund.get("id", "")
    await db.commit()
    from app.platform_services.shop_mail import notify_refund_result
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
        from app.platform_services.shop_mail import notify_refund_result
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
    rows = (await db.scalars(select(ShopCoupon).order_by(
        ShopCoupon.created_at.desc()).limit(200))).all()
    return {"coupons": [_coupon_public(c) for c in rows]}


@router.post("/coupons")
async def create_coupon(req: CouponIn, auth: AuthContext = padm,
                        db=Depends(get_db)):
    _check_coupon_fields(req)
    code = req.code.strip().upper()
    dup = await db.scalar(select(ShopCoupon).where(ShopCoupon.code == code))
    if dup:
        raise HTTPException(409, f"coupon code exists: {code}")
    c = ShopCoupon(code=code, kind=req.kind, value=req.value,
                   min_subtotal_cents=req.min_subtotal_cents,
                   max_uses=req.max_uses, active=req.active,
                   expires_at=_parse_expires(req.expires_at))
    db.add(c)
    await db.commit()
    return _coupon_public(c)


@router.put("/coupons/{coupon_id}")
async def update_coupon(coupon_id: str, req: CouponIn,
                        auth: AuthContext = padm, db=Depends(get_db)):
    c = await db.get(ShopCoupon, coupon_id)
    if not c:
        raise HTTPException(404, "coupon not found")
    _check_coupon_fields(req)
    code = req.code.strip().upper()
    dup = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.code == code, ShopCoupon.id != coupon_id))
    if dup:
        raise HTTPException(409, f"coupon code exists: {code}")
    c.code = code
    c.kind = req.kind
    c.value = req.value
    c.min_subtotal_cents = req.min_subtotal_cents
    c.max_uses = req.max_uses
    c.active = req.active
    c.expires_at = _parse_expires(req.expires_at)
    await db.commit()
    return _coupon_public(c)


@router.delete("/coupons/{coupon_id}")
async def delete_coupon(coupon_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    c = await db.get(ShopCoupon, coupon_id)
    if not c:
        raise HTTPException(404, "coupon not found")
    await db.delete(c)
    await db.commit()
    return {"ok": True}


@router.get("/coupons/{coupon_id}/usages")
async def coupon_usages(coupon_id: str, auth: AuthContext = padm,
                        db=Depends(get_db)):
    """优惠券使用明细：按 code 反查用券订单（排除已取消）。"""
    c = await db.get(ShopCoupon, coupon_id)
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


# ---------- 采购单（PO）：建单 → 下单 → 到仓校准库存 ----------
class PoLineIn(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(..., gt=0)
    unit_cost_cents: int = Field(0, ge=0)


class PurchaseOrderIn(BaseModel):
    supplier: str = ""
    expected_at: str | None = None
    note: str = ""
    lines: list[PoLineIn] = Field(..., min_length=1)


class PoReceiveLineIn(BaseModel):
    line_id: str
    qty: int = Field(..., gt=0)


class PoReceiveIn(BaseModel):
    lines: list[PoReceiveLineIn] = Field(..., min_length=1)


def _parse_iso_dt(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError as exc:
        raise HTTPException(400, f"invalid datetime: {value}") from exc


def _po_line_public(line: PurchaseOrderLine) -> dict:
    return {
        "id": line.id,
        "product_id": line.product_id,
        "variant_id": line.variant_id or "",
        "qty": line.qty,
        "received_qty": line.received_qty,
        "unit_cost_cents": line.unit_cost_cents,
    }


async def _po_public(db, po: PurchaseOrder) -> dict:
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.po_id == po.id)
        .order_by(PurchaseOrderLine.created_at))).all()
    return {
        "id": po.id,
        "po_no": po.po_no,
        "supplier": po.supplier or "",
        "status": po.status,
        "expected_at": po.expected_at.isoformat() if po.expected_at else None,
        "received_at": po.received_at.isoformat() if po.received_at else None,
        "note": po.note or "",
        "created_at": po.created_at.isoformat() if po.created_at else None,
        "lines": [_po_line_public(ln) for ln in lines],
    }


async def _get_po(db, po_id: str) -> PurchaseOrder:
    po = await db.get(PurchaseOrder, po_id)
    if not po:
        raise HTTPException(404, "purchase order not found")
    return po


def _new_po_no() -> str:
    import random
    import time
    return f"PO-{int(time.time() * 1000)}-{random.randint(100, 999)}"


@router.get("/purchase-orders")
async def list_purchase_orders(status: str = "", limit: int = 100,
                               auth: AuthContext = padm, db=Depends(get_db)):
    q = select(PurchaseOrder).order_by(PurchaseOrder.created_at.desc()).limit(
        min(max(limit, 1), 500))
    if status:
        q = q.where(PurchaseOrder.status == status)
    rows = (await db.scalars(q)).all()
    return {"purchase_orders": [await _po_public(db, po) for po in rows]}


@router.post("/purchase-orders")
async def create_purchase_order(req: PurchaseOrderIn, auth: AuthContext = padm,
                                db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    for line in req.lines:
        product = await db.get(Product, line.product_id)
        if not product or product.tenant_id != ptid:
            raise HTTPException(400, f"product not found: {line.product_id}")
        if line.variant_id:
            variant = await db.get(ProductVariant, line.variant_id)
            if (not variant or variant.product_id != product.id
                    or variant.tenant_id != ptid):
                raise HTTPException(
                    400, f"variant not found: {line.variant_id}")
    po = PurchaseOrder(
        tenant_id=ptid,
        po_no=_new_po_no(),
        supplier=(req.supplier or "").strip(),
        status="draft",
        expected_at=_parse_iso_dt(req.expected_at),
        note=(req.note or "").strip(),
    )
    db.add(po)
    await db.flush()
    for line in req.lines:
        db.add(PurchaseOrderLine(
            po_id=po.id,
            product_id=line.product_id,
            variant_id=(line.variant_id or "").strip(),
            qty=line.qty,
            unit_cost_cents=line.unit_cost_cents,
        ))
    await db.commit()
    return await _po_public(db, po)


@router.post("/purchase-orders/{po_id}/submit")
async def submit_purchase_order(po_id: str, auth: AuthContext = padm,
                                db=Depends(get_db)):
    po = await _get_po(db, po_id)
    if po.status != "draft":
        raise HTTPException(400, f"cannot submit from status {po.status}")
    po.status = "ordered"
    await db.commit()
    return await _po_public(db, po)


@router.post("/purchase-orders/{po_id}/cancel")
async def cancel_purchase_order(po_id: str, auth: AuthContext = padm,
                                db=Depends(get_db)):
    po = await _get_po(db, po_id)
    if po.status not in ("draft", "ordered"):
        raise HTTPException(400, f"cannot cancel from status {po.status}")
    po.status = "cancelled"
    await db.commit()
    return await _po_public(db, po)


@router.post("/purchase-orders/{po_id}/receive")
async def receive_purchase_order(po_id: str, req: PoReceiveIn,
                                 auth: AuthContext = padm, db=Depends(get_db)):
    """到仓收货：按行增量入库，自动校准 Product / ProductVariant.stock。"""
    po = await _get_po(db, po_id)
    if po.status not in ("ordered", "partial"):
        raise HTTPException(400, f"cannot receive from status {po.status}")
    lines = {ln.id: ln for ln in (await db.scalars(
        select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id))).all()}
    for item in req.lines:
        line = lines.get(item.line_id)
        if not line:
            raise HTTPException(400, f"line not found: {item.line_id}")
        remaining = line.qty - line.received_qty
        if item.qty > remaining:
            raise HTTPException(
                400, f"receive qty {item.qty} exceeds remaining {remaining}")
        line.received_qty += item.qty
        if line.variant_id:
            await db.execute(
                update(ProductVariant)
                .where(ProductVariant.id == line.variant_id)
                .values(stock=ProductVariant.stock + item.qty))
        else:
            await db.execute(
                update(Product)
                .where(Product.id == line.product_id)
                .values(stock=Product.stock + item.qty))
    all_done = all(ln.received_qty >= ln.qty for ln in lines.values())
    any_recv = any(ln.received_qty > 0 for ln in lines.values())
    if all_done:
        po.status = "received"
        po.received_at = datetime.utcnow()
    elif any_recv:
        po.status = "partial"
    await db.commit()
    return await _po_public(db, po)


# ---------- 运营自动化（低库存 / 汇率） ----------
class AutomationRunIn(BaseModel):
    kinds: list[str] = Field(default_factory=lambda: ["low_stock_patrol",
                                                       "fx_reprice"])


@router.post("/automation/run")
async def trigger_automation(req: AutomationRunIn, auth: AuthContext = padm,
                             db=Depends(get_db)):
    from app.platform_services import shop_automation as auto
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    try:
        runs = await auto.run_kinds(db, ptid, req.kinds)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"runs": [auto._run_public(r) for r in runs]}


@router.get("/automation/runs")
async def list_automation_runs(limit: int = 50, auth: AuthContext = padm,
                               db=Depends(get_db)):
    from app.platform_services import shop_automation as auto
    rows = (await db.scalars(
        select(OpsAutomationRun).order_by(OpsAutomationRun.created_at.desc())
        .limit(min(max(limit, 1), 200)))).all()
    return {"runs": [auto._run_public(r) for r in rows]}


@router.get("/fx-rates")
async def list_fx_rates(auth: AuthContext = padm, db=Depends(get_db)):
    rows = (await db.scalars(select(FxRate).order_by(FxRate.currency))).all()
    return {"rates": [{"currency": r.currency, "rate_to_usd": r.rate_to_usd,
                       "source": r.source,
                       "updated_at": (r.updated_at.isoformat()
                                      if r.updated_at else None)}
                      for r in rows]}


class ZonePriceIn(BaseModel):
    price_cents: int = Field(..., gt=0)
    currency: str = ""


@router.get("/products/{product_id}/zone-prices")
async def list_product_zone_prices(product_id: str, auth: AuthContext = padm,
                                   db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    rows = (await db.scalars(select(ProductZonePrice).where(
        ProductZonePrice.product_id == product_id))).all()
    return {"prices": [{"id": r.id, "product_id": r.product_id,
                        "zone_id": r.zone_id, "price_cents": r.price_cents,
                        "currency": r.currency} for r in rows]}


@router.put("/products/{product_id}/zone-prices/{zone_id}")
async def upsert_product_zone_price(product_id: str, zone_id: str,
                                    req: ZonePriceIn,
                                    auth: AuthContext = padm,
                                    db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    z = await db.get(ShippingZone, zone_id)
    if not z or z.tenant_id != ptid:
        raise HTTPException(404, "zone not found")
    row = await db.scalar(select(ProductZonePrice).where(
        ProductZonePrice.product_id == product_id,
        ProductZonePrice.zone_id == zone_id))
    currency = (req.currency or getattr(z, "currency", None) or "USD").upper()
    if row:
        row.price_cents = req.price_cents
        row.currency = currency
    else:
        row = ProductZonePrice(product_id=product_id, zone_id=zone_id,
                               price_cents=req.price_cents, currency=currency)
        db.add(row)
    await db.commit()
    return {"id": row.id, "product_id": row.product_id, "zone_id": row.zone_id,
            "price_cents": row.price_cents, "currency": row.currency}


@router.post("/products/sync-waffo")
async def sync_products_waffo(auth: AuthContext = padm, db=Depends(get_db)):
    """为尚未映射的 waffo 渠道商品创建远端一次性商品并回写 waffo_product_id。"""
    from app.platform_services import shop_waffo_sync as sync
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    return await sync.sync_waffo_products(db, ptid)


@router.get("/products/{product_id}/waffo")
async def get_product_waffo(product_id: str, auth: AuthContext = padm,
                            db=Depends(get_db)):
    """本地商品 ↔ Waffo 商品互查。"""
    from app.platform_services import shop_waffo_sync as sync
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    return await sync.lookup_waffo_product(db, p)


@router.get("/inventory")
async def list_inventory(sku_level: int = 1, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """库存台账：默认 SKU 粒度（有规格看 variant，无规格看商品主档）。"""
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    products = (await db.scalars(select(Product).where(
        Product.tenant_id == ptid).order_by(Product.name))).all()
    variants = (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == ptid,
        ProductVariant.active.is_(True)))).all()
    by_pid: dict[str, list] = {}
    for v in variants:
        by_pid.setdefault(v.product_id, []).append(v)
    rows = []
    for p in products:
        vs = by_pid.get(p.id) or []
        if sku_level and vs:
            for v in vs:
                rows.append({
                    "product_id": p.id, "product_name": p.name,
                    "variant_id": v.id, "sku": v.sku,
                    "options": v.options or {},
                    "price_cents": v.price_cents or p.price_cents,
                    "currency": p.currency,
                    "stock": v.stock,
                    "safety_stock": v.safety_stock,
                    "low_stock": v.stock <= v.safety_stock,
                    "level": "sku",
                })
        else:
            stock = sum(v.stock for v in vs) if vs else p.stock
            rows.append({
                "product_id": p.id, "product_name": p.name,
                "variant_id": None, "sku": "",
                "options": {},
                "price_cents": p.price_cents,
                "currency": p.currency,
                "stock": stock,
                "safety_stock": p.safety_stock,
                "low_stock": (stock <= p.safety_stock) if not vs
                else any(v.stock <= v.safety_stock for v in vs),
                "level": "product",
            })
    return {"items": rows,
            "sku_count": sum(1 for r in rows if r["level"] == "sku"),
            "low_stock_count": sum(1 for r in rows if r["low_stock"])}
