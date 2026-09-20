"""批次 D · D5 agent 服务账号管理（平台身份域）。

agent 账号是独立身份：创建时生成 token 并只回一次，之后只回掩码；账号
权限用 ``role`` + ``scopes`` 收窄，审计侧通过 ``actor_kind="agent"`` 与
人类用户区分。管理接口只允许租户 owner/admin 调用。
"""
import hashlib
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from thor.api.deps import AuthContext, require_admin
from thor.domain.d5_roles import AgentServiceAccount, TENANT_ROLES
from thor.domain.models import uid
from thor_platform.db import get_db

router = APIRouter(prefix="/v1/admin/agent-accounts", tags=["admin-agent"])

TOKEN_PREFIX = "map_agent_"


class AgentAccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    role: str = Field(default="member", max_length=32)
    scopes: list[str] = Field(default_factory=list)


class AgentAccountActiveIn(BaseModel):
    active: bool


def _hash_token(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def _mask_token(plain: str) -> str:
    return f"{TOKEN_PREFIX}...{plain[-4:]}" if len(plain) > 4 else "****"


def _public(row: AgentServiceAccount) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "token_masked": row.token_masked,
        "role": row.role,
        "scopes": row.scopes,
        "active": row.active,
        "last_used_at": row.last_used_at.isoformat()
        if row.last_used_at else None,
        "created_at": row.created_at.isoformat(),
    }


@router.get("")
async def list_agent_accounts(auth: AuthContext = Depends(require_admin),
                              db=Depends(get_db)):
    rows = (await db.scalars(select(AgentServiceAccount).where(
        AgentServiceAccount.tenant_id == auth.tenant_id)
        .order_by(AgentServiceAccount.created_at.desc()))).all()
    return [_public(r) for r in rows]


@router.post("")
async def create_agent_account(req: AgentAccountIn,
                               auth: AuthContext = Depends(require_admin),
                               db=Depends(get_db)):
    if req.role not in TENANT_ROLES:
        raise HTTPException(422, f"unknown role: {req.role}")
    if req.role in ("owner", "admin"):
        raise HTTPException(400, "agent account cannot be owner/admin")
    plain = f"{TOKEN_PREFIX}{secrets.token_urlsafe(24)}"
    row = AgentServiceAccount(
        id=uid(), tenant_id=auth.tenant_id, name=req.name,
        token_hash=_hash_token(plain), token_masked=_mask_token(plain),
        role=req.role, scopes=list(dict.fromkeys(req.scopes)))
    db.add(row)
    await db.commit()
    return {**_public(row), "token": plain}


@router.patch("/{account_id}")
async def set_agent_account_active(account_id: str, req: AgentAccountActiveIn,
                                   auth: AuthContext = Depends(require_admin),
                                   db=Depends(get_db)):
    row = await db.get(AgentServiceAccount, account_id)
    if not row or row.tenant_id != auth.tenant_id:
        raise HTTPException(404, "agent account not found")
    row.active = req.active
    await db.commit()
    return _public(row)


@router.delete("/{account_id}", status_code=204)
async def revoke_agent_account(account_id: str,
                               auth: AuthContext = Depends(require_admin),
                               db=Depends(get_db)):
    row = await db.get(AgentServiceAccount, account_id)
    if not row or row.tenant_id != auth.tenant_id:
        raise HTTPException(404, "agent account not found")
    await db.delete(row)
    await db.commit()
