import json
import asyncio
import logging
from datetime import datetime
from uuid import uuid4
from fastapi import APIRouter, Header, HTTPException, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from thor.core.config import settings
from thor.core.db import get_db, set_service_context, set_tenant_context
from thor.core.redis_client import redis_client
from thor.domain.models import Artifact, Run, RunStatus
from thor.domain.d5_roles import AgentServiceAccount

router = APIRouter(prefix="/internal", tags=["internal"])
log = logging.getLogger(__name__)

def verify_internal(request: Request, x_internal_token: str = Header(default="")):
    from thor.core.service_credentials import require_thor_internal_request
    require_thor_internal_request(request, x_internal_token)


def verify_agent_connector_or_internal(
        request: Request, x_internal_token: str = Header(default="")):
    """Only the three registered agent/usage routes may use this dependency."""
    if "x-service-identity" in request.headers:
        from thor.core.service_credentials import require_commerce_thor_connector
        require_commerce_thor_connector(request, x_internal_token)
    else:
        verify_internal(request, x_internal_token)


def verify_commerce_rpc_or_internal(
        request: Request, x_internal_token: str = Header(default="")):
    """Only analytics/query and model/chat may use this dependency."""
    if "x-service-identity" in request.headers:
        from thor.core.service_credentials import require_commerce_thor_rpc
        require_commerce_thor_rpc(request, x_internal_token)
    else:
        verify_internal(request, x_internal_token)


class AgentAssertionVerificationIn(BaseModel):
    token: str = Field(min_length=1, max_length=8192)


@router.post("/agent/assertions/verify",
             dependencies=[Depends(verify_agent_connector_or_internal)])
async def internal_verify_agent_assertion(
        req: AgentAssertionVerificationIn, db=Depends(get_db)):
    """Verify only short-lived Thor MCP assertions and their live account."""
    import time
    import jwt
    from redis.exceptions import RedisError
    from sqlalchemy.exc import SQLAlchemyError
    from thor.core.redis_client import get_redis
    from thor.security.jwt_keys import verify

    try:
        claims = verify(req.token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "agent assertion expired") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "invalid agent assertion") from exc
    if (claims.get("typ") != "mcp_agent"
            or any(not isinstance(claims.get(key), str) or not claims[key]
                   for key in ("sub", "tid", "jti", "role"))
            or not isinstance(claims.get("scopes"), list)
            or any(not isinstance(scope, str) or not scope for scope in claims["scopes"])
            or type(claims.get("iat")) is not int
            or type(claims.get("exp")) is not int
            or not 0 < claims["exp"] - claims["iat"] <= 60
            or claims["iat"] > int(time.time())):
        raise HTTPException(401, "invalid agent assertion claims")
    try:
        redis = await get_redis()
        if await redis.exists(f"jwt:revoked:{claims['jti']}"):
            raise HTTPException(401, "agent assertion revoked")
    except RedisError as exc:
        raise HTTPException(503, "agent assertion revocation authority unavailable") from exc
    try:
        await set_service_context(db)
        account = await db.scalar(select(AgentServiceAccount).where(
            AgentServiceAccount.id == claims["sub"], AgentServiceAccount.active.is_(True)))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "agent account authority unavailable") from exc
    if (account is None or account.tenant_id != claims["tid"]
            or account.role != claims["role"]
            or sorted(account.scopes or []) != sorted(claims["scopes"])):
        raise HTTPException(401, "agent account assertion is stale or revoked")
    return {key: claims[key] for key in (
        "sub", "tid", "jti", "typ", "role", "scopes", "iat", "exp")}


class LegacyTokenVerificationIn(BaseModel):
    token: str = Field(min_length=1, max_length=8192)


@router.post("/platform/auth/verify",
             dependencies=[Depends(verify_internal)])
async def internal_verify_legacy_token(req: LegacyTokenVerificationIn):
    """Verify a Thor JWT within its issuing authority for Commerce cutover."""
    import jwt
    from thor.security.jwt_keys import verify

    try:
        claims = verify(req.token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "invalid token") from exc
    return {key: claims[key] for key in (
        "sub", "tid", "jti", "typ", "role", "padm", "scopes", "exp")
            if key in claims}


class ModelChatIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    model: str = Field(min_length=1, max_length=128)
    purpose: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    messages: list[dict] = Field(min_length=1, max_length=100)
    tools: list[dict] | None = Field(default=None, max_length=32)
    timeout_seconds: int = Field(default=60, ge=1, le=90)


class AnalyticsQueryIn(BaseModel):
    metric: str = Field(min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_]*$")
    tenant_id: str = Field(min_length=1, max_length=36)
    env: str = Field(min_length=1, max_length=32)
    since: datetime | None = None
    status_in: list[str] | None = Field(default=None, max_length=32)
    limit: int = Field(default=1000, ge=1, le=100_000)
    dimensions: list[str] = Field(default_factory=list, max_length=16)
    shape: bool = False


@router.post("/platform/analytics/query", dependencies=[Depends(verify_commerce_rpc_or_internal)])
async def internal_analytics_query(req: AnalyticsQueryIn, db=Depends(get_db)):
    """Resolve registered metrics in Thor without shipping its source to Commerce."""
    from thor.data.analytics.data_api import data_api, shape_endpoint_response

    await set_service_context(db)
    result = await data_api.query_async(
        req.metric, tenant_id=req.tenant_id, env=req.env,
        since=req.since, status_in=tuple(req.status_in) if req.status_in else None,
        limit=req.limit,
        dimensions={"dimensions": tuple(req.dimensions), "_db": db})
    return {"result": shape_endpoint_response(req.metric, result)
            if req.shape else result}


@router.post("/platform/model/chat", dependencies=[Depends(verify_commerce_rpc_or_internal)])
async def internal_model_chat(req: ModelChatIn, db=Depends(get_db)):
    """Keep tenant routing, budget and metering inside the Thor authority."""
    from thor.domain.models import UsageRecord
    from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
    from thor.llm_runtime.model_router import ModelRouter
    from thor.platform_services.billing import BillingService
    from thor.platform_services.cost_timeseries import CostTimeseries
    from thor.platform_services.policy import PolicyService

    await set_service_context(db)
    router = ModelRouter.get()
    policy = await PolicyService.get(db, req.tenant_id)
    estimated_prompt, estimated_completion = router.estimate_tokens(req.messages)
    estimated_cost = router.estimate_cost_usd(
        "", req.model, estimated_prompt, estimated_completion)
    scope = f"commerce:{req.purpose}:{req.tenant_id}:{uuid4().hex[:12]}"
    try:
        await BudgetGuard.reserve(req.tenant_id, scope, estimated_cost, policy)
    except BudgetExceeded as exc:
        raise HTTPException(429, {"reason": "budget_exceeded",
                                  "scope": exc.scope}) from exc

    try:
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, req.tenant_id)
        result = await asyncio.wait_for(
            router.chat(req.model, req.messages, req.tools,
                        tenant_id=req.tenant_id,
                        tenant_token=tenant_token),
            timeout=req.timeout_seconds)
    except Exception as exc:
        try:
            await BudgetGuard.settle(req.tenant_id, scope, estimated_cost, 0.0)
        except Exception:
            log.exception("failed to release model budget tenant=%s", req.tenant_id)
        raise HTTPException(503, "Thor model service unavailable") from exc

    actual_cost = float(result.cost_usd or 0.0)
    try:
        await BudgetGuard.settle(req.tenant_id, scope, estimated_cost, actual_cost)
        await CostTimeseries.record(req.tenant_id, actual_cost)
    except Exception:
        log.exception("failed to settle model cost tenant=%s", req.tenant_id)
    usage = result.usage or {}
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    if prompt + completion:
        try:
            db.add(UsageRecord(
                tenant_id=req.tenant_id, workspace_id="", run_id="",
                kind="tokens", quantity=prompt + completion,
                detail={"prompt": prompt, "completion": completion,
                        "by_model": {req.model: prompt + completion},
                        "cost_usd": round(actual_cost, 6),
                        "source": req.purpose}))
            await db.commit()
        except Exception:
            await db.rollback()
            log.exception("failed to record model usage tenant=%s", req.tenant_id)
    else:
        await db.commit()
    return {
        "content": result.content or "", "usage": usage,
        "cost_usd": actual_cost,
        "tool_calls": [{"id": call.id, "name": call.name, "args": call.args}
                       for call in result.tool_calls],
    }


# ---------- 平台域内部端点（微服务分库后由 service_client 调用） ----------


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
             dependencies=[Depends(verify_agent_connector_or_internal)])
async def internal_record_usage(req: UsageRecordReq, db=Depends(get_db)):
    """Persist one platform-owned metering fact for a trusted service."""
    from thor.platform.infra.service_client import PlatformClient
    await PlatformClient(force_local=True).record_usage(
        req.model_dump(), db=db)
    return {"ok": True}


@router.post("/agent/resolve", dependencies=[Depends(verify_agent_connector_or_internal)])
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
