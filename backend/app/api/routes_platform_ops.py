"""平台运营子路由：采购 PO、自动化、区域定价、管道观测、库存台账。

从 routes_platform 拆出（#38），前缀仍为 /v1/platform。"""
import logging
import asyncio
import time
from datetime import datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, func, text

from app.api.deps import AuthContext, require_platform_admin
from app.config import settings
from app.domain.models import (ApiKey, BillingAccount, PLATFORM_TENANT_SLUG,
                               RiskRule, Tenant)
from app.infra.db import get_db
from app.infra.redis_client import get_redis

log = logging.getLogger("api.platform.ops")
router = APIRouter(prefix="/v1/platform", tags=["platform-ops"])
padm = Depends(require_platform_admin)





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
        "scope": "platform-api-container",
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


async def _probe_commerce_service(name: str, base_url: str) -> dict:
    if not base_url:
        return {"name": name, "ok": False, "status_code": None,
                "latency_ms": None, "detail": "service URL not configured"}
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=1.0)) as client:
            response = await client.get(f"{base_url.rstrip('/')}/readyz")
        return {"name": name, "ok": response.status_code == 200,
                "status_code": response.status_code,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "detail": "ready" if response.status_code == 200 else "not ready"}
    except httpx.HTTPError:
        return {"name": name, "ok": False, "status_code": None,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "detail": "unreachable"}


@router.get("/commerce-health")
async def commerce_health(auth: AuthContext = padm, db=Depends(get_db)):
    """Readiness for the services that actually power the online store."""
    platform_ok = True
    details = []
    try:
        await db.execute(text("SELECT 1"))
        redis = await get_redis()
        await redis.ping()
    except Exception:
        platform_ok = False
        log.exception("platform commerce dependencies are not ready")
    details.append({"name": "platform-api", "ok": platform_ok,
                    "status_code": 200 if platform_ok else 503,
                    "latency_ms": None,
                    "detail": "ready" if platform_ok else "database or redis unavailable"})
    probes = await asyncio.gather(*(
        _probe_commerce_service(name, getattr(settings, setting, ""))
        for name, setting in (
            ("catalog", "CATALOG_SERVICE_URL"),
            ("order", "ORDER_SERVICE_URL"),
            ("erp", "ERP_SERVICE_URL"),
            ("support", "SUPPORT_SERVICE_URL"),
        )
    ))
    details.extend(probes)
    healthy = sum(1 for item in details if item["ok"])
    unhealthy = len(details) - healthy
    return {"services": details, "healthy": healthy, "unhealthy": unhealthy,
            "status": "ok" if unhealthy == 0 else "degraded"}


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
    return {"logs": recent_logs(level=level, query=query, limit=limit),
            "scope": "platform-api", "durable": False,
            "retention": "current_process"}


@router.get("/token-usage")
async def token_usage(auth: AuthContext = padm, db=Depends(get_db)):
    """Token 计费：平台/商家 token 用量、api-key 与网关地址。"""
    ptid = await db.scalar(select(Tenant.id).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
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
