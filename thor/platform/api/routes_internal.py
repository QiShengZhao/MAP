import json
from datetime import datetime
from fastapi import APIRouter, Header, HTTPException, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from thor_platform.config import settings
from thor_platform.db import get_db, set_service_context, set_tenant_context
from thor_platform.redis_client import redis_client
from thor.domain.models import Artifact, Run, RunStatus
from thor.domain.d5_roles import AgentServiceAccount

router = APIRouter(prefix="/internal", tags=["internal"])

def verify_internal(x_internal_token: str = Header(...)):
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


# ---------- 平台域内部端点（微服务分库后由 service_client 调用） ----------

@router.get("/platform/tenant", dependencies=[Depends(verify_internal)])
async def internal_platform_tenant(db=Depends(get_db)):
    from thor.platform.infra.service_client import PlatformClient
    return {"tenant_id":
            await PlatformClient(force_local=True).platform_tenant_id(db)}


@router.get("/platform/users/{user_id}", dependencies=[Depends(verify_internal)])
async def internal_user_brief(user_id: str, db=Depends(get_db)):
    from thor.platform.infra.service_client import PlatformClient
    return await PlatformClient(force_local=True).user_brief(user_id, db)


class UsageRecordReq(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    workspace_id: str = Field(default="", max_length=36)
    run_id: str = Field(default="", max_length=36)
    kind: str = Field(min_length=1, max_length=32)
    detail: dict = Field(default_factory=dict)
    quantity: int = Field(gt=0)


@router.post("/platform/usage-records",
             dependencies=[Depends(verify_internal)])
async def internal_record_usage(req: UsageRecordReq, db=Depends(get_db)):
    """Persist one platform-owned metering fact for a trusted service."""
    from thor.platform.infra.service_client import PlatformClient
    await PlatformClient(force_local=True).record_usage(
        req.model_dump(), db=db)
    return {"ok": True}


@router.post("/agent/resolve", dependencies=[Depends(verify_internal)])
async def internal_resolve_agent_account(
        x_agent_account_id: str = Header(...), db=Depends(get_db)):
    """Return the identity of an active MCP service account.

    Only a Compose-internal caller possessing ``X-Internal-Token`` reaches
    this endpoint.  The caller presents a short-lived signed assertion to the
    Shop/ERP MCP service; that service then asks this endpoint to verify that
    the referenced account still exists and is active.  No account secret is
    stored in an MCP configuration or sent across this RPC.
    """
    account_id = x_agent_account_id.strip()
    if not account_id:
        raise HTTPException(401, "invalid agent account")
    await set_service_context(db)
    account = await db.scalar(select(AgentServiceAccount).where(
        AgentServiceAccount.id == account_id,
        AgentServiceAccount.active.is_(True)))
    if account is None:
        raise HTTPException(401, "invalid agent account")
    account.last_used_at = datetime.utcnow()
    await db.commit()
    return {"id": account.id, "tenant_id": account.tenant_id,
            "role": account.role, "scopes": account.scopes or []}


# ---------- 商家店铺内部端点（catalog/order 经 service_client 调用） ----------

class SellerShopApplyReq(BaseModel):
    tenant_id: str
    store_name: str
    store_slug: str
    store_logo: str = ""
    description: str = ""
    contact_email: str = ""
    names: dict = {}


@router.post("/platform/shops/apply", dependencies=[Depends(verify_internal)])
async def internal_apply_shop(req: SellerShopApplyReq, db=Depends(get_db)):
    """Platform-owned write boundary for ERP seller applications."""
    from thor.platform.infra.service_client import PlatformClient
    await set_tenant_context(db, req.tenant_id)
    result = await PlatformClient(force_local=True).apply_seller_shop(
        tenant_id=req.tenant_id, store_name=req.store_name,
        store_slug=req.store_slug, store_logo=req.store_logo,
        description=req.description, contact_email=req.contact_email,
        names=req.names, db=db)
    await db.commit()
    return result

@router.get("/platform/shops", dependencies=[Depends(verify_internal)])
async def internal_list_shops(db=Depends(get_db)):
    from thor.platform.infra.service_client import PlatformClient
    await set_service_context(db)
    return await PlatformClient(force_local=True).list_active_seller_shops(db)


@router.get("/platform/shops/by-tenant/{tenant_id}",
            dependencies=[Depends(verify_internal)])
async def internal_shop_by_tenant(tenant_id: str, db=Depends(get_db)):
    from thor.platform.infra.service_client import PlatformClient
    await set_tenant_context(db, tenant_id)
    return await PlatformClient(force_local=True).seller_shop_by_tenant(
        tenant_id, db)


@router.post("/platform/shops/ensure-platform",
             dependencies=[Depends(verify_internal)])
async def internal_ensure_platform_shop(db=Depends(get_db)):
    """Idempotently create the Platform-owned default storefront."""
    from thor.platform.infra.service_client import PlatformClient
    client = PlatformClient(force_local=True)
    tenant_id = await client.platform_tenant_id(db)
    await set_tenant_context(db, tenant_id)
    result = await client.ensure_platform_shop(db)
    await db.commit()
    return result


@router.get("/platform/shops/{slug}", dependencies=[Depends(verify_internal)])
async def internal_shop_by_slug(slug: str, db=Depends(get_db)):
    from thor.platform.infra.service_client import PlatformClient
    await set_service_context(db)
    return await PlatformClient(force_local=True).seller_shop_by_slug(slug, db)

class SidecarArtifactReq(BaseModel):
    tenant_id: str
    session_id: str
    name: str
    storage_key: str
    size: int
    mime: str

@router.post("/artifacts", dependencies=[Depends(verify_internal)])
async def sidecar_artifact(req: SidecarArtifactReq, db=Depends(get_db)):
    await set_tenant_context(db, req.tenant_id)
    run = (await db.execute(select(Run).where(
        Run.tenant_id == req.tenant_id,
        Run.session_id == req.session_id, Run.status == RunStatus.running)
        .order_by(Run.created_at.desc()).limit(1))).scalar_one_or_none()
    a = Artifact(tenant_id=req.tenant_id, run_id=run.id if run else "",
                 session_id=req.session_id, name=req.name,
                 storage_key=req.storage_key, mime_type=req.mime,
                 size_bytes=req.size)
    db.add(a)
    await db.commit()
    if run:
        await redis_client.publish(
            f"tenant:{req.tenant_id}:run:{run.id}:events",
            json.dumps({"seq": 0, "type": "artifact.created",
                        "payload": {"artifact_id": a.id, "name": a.name}}))
    return {"ok": True, "artifact_id": a.id}


@router.get("/platform/erp-identity", dependencies=[Depends(verify_internal)])
async def internal_erp_identity(user_id: str, tenant_id: str, enforce_scope: bool = True, db=Depends(get_db)):
    from thor.security.erp_identity import resolve_erp_identity
    return await resolve_erp_identity(db, user_id, tenant_id, enforce_scope=enforce_scope)
