from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update
from thor_platform.db import get_db
from thor.api.deps import get_auth, get_tenant_allowed_models, require_admin
from thor.domain.models import AgentDef

router = APIRouter(prefix="/v1/agents", tags=["agents"])
models_router = APIRouter(prefix="/v1/models", tags=["models"])


async def _check_model_allowed(tenant_id: str, model: str):
    """管理端白名单校验（空名单=不限制）。"""
    allowed = await get_tenant_allowed_models(tenant_id)
    if allowed and model not in allowed:
        raise HTTPException(
            422, f"model '{model}' 不在管理员允许的模型列表中")

class AgentReq(BaseModel):
    name: str
    description: str = ""
    instructions: str = ""
    model: str = "gpt-4o"
    tools: list[str] = []
    handoffs: list[str] = []
    as_tool: bool = False
    is_default: bool = False
    enabled: bool = True
    application_id: str = ""
    change_reason: str = ""  # 审计：落 AgentVersion.change_reason

@router.post("")
async def create_agent(req: AgentReq, auth=Depends(require_admin), db=Depends(get_db)):
    await _check_model_allowed(auth.tenant_id, req.model)
    if req.is_default:
        await db.execute(update(AgentDef).where(
            AgentDef.tenant_id == auth.tenant_id).values(is_default=False))
    a = AgentDef(tenant_id=auth.tenant_id,
                 **req.model_dump(exclude={"change_reason"}))
    db.add(a)
    await db.commit()
    return {"id": a.id}

@router.get("")
async def list_agents(auth=Depends(get_auth), db=Depends(get_db)):
    rows = (await db.execute(select(AgentDef).where(
        AgentDef.tenant_id == auth.tenant_id))).scalars().all()
    return [{"id": a.id, "name": a.name, "model": a.model,
             "handoffs": a.handoffs, "as_tool": a.as_tool,
             "is_default": a.is_default, "enabled": a.enabled,
             "application_id": a.application_id} for a in rows]

@router.put("/{agent_id}")
async def update_agent(agent_id: str, req: AgentReq,
                       auth=Depends(require_admin), db=Depends(get_db)):
    a = await db.get(AgentDef, agent_id)
    if not a or a.tenant_id != auth.tenant_id:
        raise HTTPException(404)
    await _check_model_allowed(auth.tenant_id, req.model)
    if req.is_default:
        await db.execute(update(AgentDef).where(
            AgentDef.tenant_id == auth.tenant_id).values(is_default=False))
    for k, v in req.model_dump(exclude={"change_reason"}).items():
        setattr(a, k, v)
    # 版本审计元数据：before_flush 钩子(version_models.py)读 session.info
    # 填充 AgentVersion.created_by / change_reason；不填则该两列为空。
    db.info["version_created_by"] = auth.user_id
    db.info["version_change_reason"] = req.change_reason
    await db.commit()
    return {"ok": True}


@models_router.get("")
async def list_models(auth=Depends(get_auth), db=Depends(get_db)):
    """客户端模型下拉：白名单 ∩ 平台可用模型（空白名单=全部）。
    附带月度 token 配额状态。"""
    from thor.platform_services.billing import BillingService
    from thor.llm_runtime.model_router import ModelRouter
    supported = ModelRouter.get().supported_models()
    allowed = await get_tenant_allowed_models(auth.tenant_id)
    models = [m for m in supported if m in allowed] if allowed else supported
    quota = await BillingService.quota_state(db, auth.tenant_id)
    return {"models": models, "allowed_models": allowed, "quota": quota}