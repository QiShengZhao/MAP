"""Thor 平台运营：管道观测、宿主机状态、日志、Token 与 API Key。

从 routes_platform 拆出（#38），前缀仍为 /v1/platform。"""
import logging
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from thor.api.deps import AuthContext, require_platform_admin
from thor.core.config import settings
from thor.domain.models import ApiKey, BillingAccount, Tenant
from thor.core.db import get_db
from thor.core.redis_client import get_redis

log = logging.getLogger("api.platform.ops")
router = APIRouter(prefix="/v1/platform", tags=["platform-ops"])
padm = Depends(require_platform_admin)


@router.get("/observability/pipelines")
async def observability_pipelines(auth: AuthContext = padm):
    """#40：异步管道心跳状态；stale 表示失联需告警。"""
    from thor.platform_services.pipeline_health import pipeline_status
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


@router.get("/logs")
async def platform_logs(
    level: str | None = None,
    query: str = "",
    limit: int = 200,
    auth: AuthContext = padm,
):
    """日志管理：读取 api 进程最近日志（内存环形缓冲）。"""
    from thor.platform_services.log_buffer import recent_logs
    limit = max(1, min(limit, 1000))
    return {"logs": recent_logs(level=level, query=query, limit=limit),
            "scope": "platform-api", "durable": False,
            "retention": "current_process"}


@router.get("/token-usage")
async def token_usage(auth: AuthContext = padm, db=Depends(get_db)):
    """Thor tenant token usage, API keys and model gateway address."""
    accounts = (await db.scalars(select(BillingAccount))).all()
    tenants = {t.id: t for t in (await db.scalars(select(Tenant))).all()}
    rows = [{"type": "tenant", "tenant_id": account.tenant_id,
             "name": tenants[account.tenant_id].name
             if account.tenant_id in tenants else account.tenant_id,
             "api_key": account.newapi_token_key or "",
             "tokens_used": int(account.tokens_used),
             "monthly_token_quota": int(account.monthly_token_quota)}
            for account in sorted(accounts, key=lambda a: -int(a.tokens_used))]
    return {"api_base": settings.NEWAPI_PUBLIC_URL or settings.NEWAPI_BASE_URL or "",
            "rows": rows,
            "tenants_total_tokens_used": sum(int(a.tokens_used) for a in accounts)}


class TokenQuotaReq(BaseModel):
    monthly_token_quota: int = Field(0, ge=0)


@router.put("/token-usage/{tenant_id}/quota")
async def set_token_quota(tenant_id: str, req: TokenQuotaReq,
                          auth: AuthContext = padm, db=Depends(get_db)):
    """配置租户月度 token 配额。"""
    from thor.platform_services.billing import BillingService
    acc = await BillingService.get_account(db, tenant_id)
    acc.monthly_token_quota = req.monthly_token_quota
    await db.commit()
    return {"ok": True, "monthly_token_quota": acc.monthly_token_quota}


@router.post("/token-usage/{tenant_id}/generate-key")
async def generate_token_key(tenant_id: str, auth: AuthContext = padm,
                             db=Depends(get_db)):
    """生成/刷新租户在 new-api 的调用令牌。"""
    from thor.platform_services.billing import BillingService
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
    """Thor 租户列表，供 API Key / 配额等管理下拉使用。"""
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
    """API Key 管理：列出租户的多个调用密钥。"""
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
        from thor.platform_services.newapi import get_client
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
        from thor.platform_services.newapi import get_client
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
