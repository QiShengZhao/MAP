"""平台运营子路由：采购 PO、自动化、区域定价、管道观测、库存台账。

从 routes_platform 拆出（#38），前缀仍为 /v1/platform。"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, func, update

from app.api.deps import AuthContext, require_platform_admin
from app.config import settings
from app.domain.models import (ApiKey, BillingAccount, FxRate,
                               OpsAutomationRun, Product, ProductVariant,
                               ProductZonePrice, PurchaseOrder,
                               PurchaseOrderLine, RiskRule, ShippingZone,
                               Tenant)
from app.infra.db import get_db

log = logging.getLogger("api.platform.ops")
router = APIRouter(prefix="/v1/platform", tags=["platform-ops"])
padm = Depends(require_platform_admin)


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
    from MAPstore.services.shop_common import platform_tenant_id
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
    from MAPstore.backend.platform_services import shop_automation as auto
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    try:
        runs = await auto.run_kinds(db, ptid, req.kinds)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"runs": [auto._run_public(r) for r in runs]}


@router.get("/automation/runs")
async def list_automation_runs(limit: int = 50, auth: AuthContext = padm,
                               db=Depends(get_db)):
    from MAPstore.backend.platform_services import shop_automation as auto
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
    from MAPstore.services.shop_common import platform_tenant_id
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
    from MAPstore.services.shop_common import platform_tenant_id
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
        await _emit_price_changed(tenant_id=getattr(z, "tenant_id", ""),
                                  product_id=product_id,
                                  old_cents=row.price_cents,
                                  new_cents=req.price_cents,
                                  currency=currency, source="zone_price")
        row.price_cents = req.price_cents
        row.currency = currency
    else:
        row = ProductZonePrice(product_id=product_id, zone_id=zone_id,
                               price_cents=req.price_cents, currency=currency)
        db.add(row)
    await db.commit()
    return {"id": row.id, "product_id": row.product_id, "zone_id": row.zone_id,
            "price_cents": row.price_cents, "currency": row.currency}



@router.get("/observability/pipelines")
async def observability_pipelines(auth: AuthContext = padm):
    """#40：异步管道心跳状态；stale 表示失联需告警。"""
    from app.platform_services.pipeline_health import pipeline_status
    return await pipeline_status()


@router.get("/server-health")
async def server_health(auth: AuthContext = padm):
    """平台运维：宿主机 CPU / 内存 / 磁盘 / 负载（Linux /proc 采样）。"""
    import asyncio
    import os
    import platform as _platform
    import shutil

    info = {
        "hostname": _platform.node(),
        "cpu_count": os.cpu_count() or 0,
        "load_avg": None,
        "memory": None,
        "cpu_percent": None,
        "disk": None,
        "uptime_seconds": None,
    }
    try:
        load = open("/proc/loadavg").read().split()
        info["load_avg"] = {
            "1m": float(load[0]),
            "5m": float(load[1]),
            "15m": float(load[2]),
        }
    except Exception:
        pass
    try:
        uptime = open("/proc/uptime").read().split()
        info["uptime_seconds"] = float(uptime[0])
    except Exception:
        pass
    try:
        mem: dict[str, int] = {}
        for line in open("/proc/meminfo"):
            parts = line.split()
            if len(parts) < 2:
                continue
            key = parts[0].rstrip(":")
            if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                mem[key] = int(parts[1]) * 1024  # kB -> bytes
        if mem:
            info["memory"] = mem
    except Exception:
        pass
    try:
        def _cpu_times():
            with open("/proc/stat") as f:
                parts = f.readline().split()[1:]
            return sum(int(x) for x in parts), int(parts[3]) + int(parts[4])

        total1, idle1 = _cpu_times()
        await asyncio.sleep(0.3)
        total2, idle2 = _cpu_times()
        dt = total2 - total1
        if dt > 0:
            info["cpu_percent"] = round(100 * (1 - (idle2 - idle1) / dt), 1)
    except Exception:
        pass
    try:
        disk = shutil.disk_usage("/")
        info["disk"] = {
            "total": disk.total,
            "used": disk.used,
            "free": disk.free,
        }
    except Exception:
        pass
    return info


@router.get("/logs")
async def platform_logs(
    level: str | None = None,
    query: str = "",
    limit: int = 200,
    auth: AuthContext = padm,
):
    """日志管理：读取 api 进程最近日志（内存环形缓冲）。"""
    from app.platform_services.log_buffer import recent_logs
    limit = max(1, min(limit, 1000))
    return {"logs": recent_logs(level=level, query=query, limit=limit)}


@router.get("/token-usage")
async def token_usage(auth: AuthContext = padm, db=Depends(get_db)):
    """Token 计费：平台/商家 token 用量、api-key 与网关地址。"""
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    accounts = (await db.scalars(select(BillingAccount))).all()
    platform_acc = next((a for a in accounts if a.tenant_id == ptid), None)
    merchant_accs = [a for a in accounts if a.tenant_id != ptid]
    tenants = {t.id: t for t in (await db.scalars(select(Tenant))).all()}

    def row(a: BillingAccount, typ: str) -> dict:
        t = tenants.get(a.tenant_id)
        return {
            "type": typ,
            "tenant_id": a.tenant_id,
            "name": t.name if t else a.tenant_id,
            "api_key": a.newapi_token_key or "",
            "tokens_used": int(a.tokens_used),
            "monthly_token_quota": int(a.monthly_token_quota),
        }

    rows = []
    if platform_acc:
        rows.append(row(platform_acc, "platform"))
    rows += [row(a, "merchant")
             for a in sorted(merchant_accs, key=lambda x: -int(x.tokens_used))]

    return {
        "api_base": (settings.NEWAPI_PUBLIC_URL or settings.NEWAPI_BASE_URL
                     or ""),
        "rows": rows,
        "platform_tokens_used": int(
            platform_acc.tokens_used if platform_acc else 0),
        "merchants_total_tokens_used": sum(
            int(a.tokens_used) for a in merchant_accs),
    }


class TokenQuotaReq(BaseModel):
    monthly_token_quota: int = Field(0, ge=0)


@router.put("/token-usage/{tenant_id}/quota")
async def set_token_quota(tenant_id: str, req: TokenQuotaReq,
                          auth: AuthContext = padm, db=Depends(get_db)):
    """配置租户月度 token 配额。"""
    from app.platform_services.billing import BillingService
    acc = await BillingService.get_account(db, tenant_id)
    acc.monthly_token_quota = req.monthly_token_quota
    await db.commit()
    return {"ok": True, "monthly_token_quota": acc.monthly_token_quota}


@router.post("/token-usage/{tenant_id}/generate-key")
async def generate_token_key(tenant_id: str, auth: AuthContext = padm,
                             db=Depends(get_db)):
    """生成/刷新租户在 new-api 的调用令牌。"""
    from app.platform_services.billing import BillingService
    key = await BillingService.get_tenant_newapi_token(db, tenant_id)
    await db.commit()
    if not key:
        raise HTTPException(400, "new-api gateway not configured")
    return {"ok": True, "api_key": key}


class ApiKeyCreate(BaseModel):
    tenant_id: str
    name: str = Field(min_length=1, max_length=64)
    monthly_token_quota: int = Field(0, ge=0)


@router.get("/tenants")
async def list_tenants(auth: AuthContext = padm, db=Depends(get_db)):
    """租户列表（平台/商家），供 API Key / 配额等管理下拉使用。"""
    rows = (await db.scalars(
        select(Tenant).order_by(Tenant.created_at.desc()))).all()
    return {"tenants": [
        {"id": t.id, "name": t.name, "slug": t.slug} for t in rows
    ]}


def _api_key_public(k: ApiKey, tenant_name: str = "") -> dict:
    return {
        "id": k.id,
        "tenant_id": k.tenant_id,
        "tenant_name": tenant_name or k.tenant_id,
        "name": k.name,
        "key": k.key or "",
        "monthly_token_quota": int(k.monthly_token_quota),
        "enabled": bool(k.enabled),
        "created_at": k.created_at.isoformat() if k.created_at else None,
    }


@router.get("/api-keys")
async def list_api_keys(tenant_id: str | None = None,
                        auth: AuthContext = padm, db=Depends(get_db)):
    """API Key 管理：列出平台/商户的多个调用密钥。"""
    q = select(ApiKey).order_by(ApiKey.created_at.desc())
    if tenant_id:
        q = q.where(ApiKey.tenant_id == tenant_id)
    keys = (await db.scalars(q)).all()
    tenants = {t.id: t for t in (await db.scalars(select(Tenant))).all()}
    return {"keys": [
        _api_key_public(k, tenants.get(k.tenant_id).name
                        if tenants.get(k.tenant_id) else "")
        for k in keys
    ]}


@router.post("/api-keys", status_code=201)
async def create_api_key(req: ApiKeyCreate, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """创建调用密钥，并尽力在 new-api 侧创建对应令牌。"""
    k = ApiKey(tenant_id=req.tenant_id, name=req.name,
               monthly_token_quota=req.monthly_token_quota)
    db.add(k)
    await db.flush()
    try:
        from app.platform_services.newapi import get_client
        client = get_client()
        if client.enabled:
            token_name = f"MAP-KEY:{k.id}"
            created = await client.create_token(token_name, []) or {}
            k.newapi_token_id = str(created.get("id", "") or "")
            k.key = client._db_full_key(token_name) or ""
    except Exception:
        log.exception("provision new-api token for api key failed")
    await db.commit()
    tenant = await db.get(Tenant, req.tenant_id)
    return _api_key_public(k, tenant.name if tenant else "")


@router.post("/api-keys/{key_id}/rotate")
async def rotate_api_key(key_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """刷新密钥：重新在 new-api 创建令牌并更新 key。"""
    k = await db.get(ApiKey, key_id)
    if not k:
        raise HTTPException(404, "api key not found")
    try:
        from app.platform_services.newapi import get_client
        client = get_client()
        if not client.enabled:
            raise HTTPException(400, "new-api gateway not configured")
        token_name = f"MAP-KEY:{k.id}"
        created = await client.create_token(token_name, []) or {}
        k.newapi_token_id = str(created.get("id", "") or "")
        k.key = client._db_full_key(token_name) or ""
    except HTTPException:
        raise
    except Exception:
        log.exception("rotate new-api token for api key failed")
        raise HTTPException(502, "rotate token failed")
    await db.commit()
    tenant = await db.get(Tenant, k.tenant_id)
    return _api_key_public(k, tenant.name if tenant else "")


@router.delete("/api-keys/{key_id}", status_code=204)
async def delete_api_key(key_id: str, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """删除调用密钥（本地记录；new-api 令牌停用尽力而为）。"""
    k = await db.get(ApiKey, key_id)
    if not k:
        raise HTTPException(404, "api key not found")
    await db.delete(k)
    await db.commit()
    return Response(status_code=204)


@router.get("/data-health")
async def data_health(auth: AuthContext = padm, db=Depends(get_db)):
    """#42：关键业务表行数与基线告警（绿地 vs 管道断裂）。"""
    from app.platform_services.data_health import data_health_report
    return await data_health_report(db)


@router.post("/data-health/seed-baseline")
async def seed_data_baseline(auth: AuthContext = padm, db=Depends(get_db)):
    """补齐绿地基线：缺省风控规则 + 平台租户账单账户。"""
    from app.platform_services.billing import BillingService
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    await BillingService.get_account(db, ptid)
    existing = await db.scalar(select(func.count()).select_from(RiskRule))
    created = 0
    if int(existing or 0) == 0:
        db.add(RiskRule(
            tenant_id=None,
            name="default_error_rate",
            description="基线：错误率过高时告警",
            enabled=True,
            priority=100,
            condition="error_rate > 0.5",
            action="flag",
            severity="warning",
        ))
        created = 1
    await db.commit()
    from app.platform_services.data_health import data_health_report
    report = await data_health_report(db)
    return {"seeded_risk_rules": created, "report": report}


@router.post("/products/sync-waffo")
async def sync_products_waffo(auth: AuthContext = padm, db=Depends(get_db)):
    """为尚未映射的 waffo 渠道商品创建远端一次性商品并回写 waffo_product_id。"""
    from MAPstore.backend.platform_services import shop_waffo_sync as sync
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    return await sync.sync_waffo_products(db, ptid)


@router.get("/products/{product_id}/waffo")
async def get_product_waffo(product_id: str, auth: AuthContext = padm,
                            db=Depends(get_db)):
    """本地商品 ↔ Waffo 商品互查。"""
    from MAPstore.backend.platform_services import shop_waffo_sync as sync
    from MAPstore.services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    return await sync.lookup_waffo_product(db, p)


@router.get("/inventory")
async def list_inventory(sku_level: int = 1, auth: AuthContext = padm,
                         db=Depends(get_db)):
    """库存台账：默认 SKU 粒度（有规格看 variant，无规格看商品主档）。"""
    from MAPstore.services.shop_common import platform_tenant_id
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


# ---------- 事件死信（二期批次 B · B8-6）----------
# outbox 此前没有死信概念：重试耗尽（attempts >= max_attempts）的行永久停在
# "failed"，既不再被发布循环选中，也没有任何端点看得到它——事件就这么无声无息
# 地不见了，只有人工翻表才发现。这两个端点把「查得到」和「重投得了」补上。
#
# ⚠️ erp_outbox_events 属 CATALOG 库，本模块默认会话是 PLATFORM，所以这里显式
# 用 session_for(CATALOG)，不要图省事传 Depends(get_db)。

@router.get("/ops/outbox/dead")
async def list_dead_letters(tenant_id: str = "", limit: int = 100,
                            auth=padm):
    """列出重试耗尽的领域事件。"""
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG
    from MAPstore.services.shop_erp.events import dead_letter_events

    async with session_for(CATALOG) as db:
        rows = await dead_letter_events(db, tenant_id=tenant_id,
                                        limit=max(1, min(limit, 500)))
        return {"events": [{
            "id": e.id, "tenant_id": e.tenant_id, "type": e.event_type,
            "aggregate_type": e.aggregate_type, "aggregate_id": e.aggregate_id,
            "attempts": e.attempts, "last_error": e.last_error,
            "trace_id": getattr(e, "trace_id", "") or "",
            "created_at": e.created_at.isoformat() if e.created_at else "",
        } for e in rows]}


@router.post("/ops/outbox/{event_id}/replay")
async def replay_dead_letter(event_id: str, auth=padm):
    """把一条死信放回待发布队列。

    重投**不改幂等键**：下游的去重仍然有效，重投一条已被消费过的事件不会造成
    重复处理。所以这个操作是安全的——最坏情况是白发一次。
    """
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG
    from MAPstore.services.shop_erp.events import replay_event

    async with session_for(CATALOG) as db:
        ok = await replay_event(db, event_id)
        if not ok:
            # 404 而不是静默成功：调用方点了「重投」却什么都没发生，
            # 必须让他看见，否则会以为已经修好了
            raise HTTPException(404, "dead-letter event not found")
        await db.commit()
    return {"replayed": event_id}


async def _emit_price_changed(*, tenant_id: str, product_id: str,
                              old_cents: int, new_cents: int,
                              currency: str = "", source: str = "",
                              variant_id: str = "") -> None:
    """发一条 price.changed（B8-5）。

    erp_outbox_events 属 CATALOG 库，本模块默认会话是 PLATFORM，所以走独立
    会话。失败只记日志：价格已经改成功了，事件发不出去不该让请求报错。
    """
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG
    from MAPstore.services.shop_erp.events import enqueue_price_changed

    try:
        async with session_for(CATALOG) as db:
            await enqueue_price_changed(
                db, tenant_id=tenant_id or "", product_id=product_id,
                variant_id=variant_id, old_cents=old_cents,
                new_cents=new_cents, currency=currency, source=source)
            await db.commit()
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("api.platform.ops").exception(
            "price.changed not enqueued for %s", product_id)
