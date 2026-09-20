"""批次 D · D4 商户对外业务 API Key 与限流。

与 ``backend/app/domain/models.ApiKey``（new-api 调用密钥）无关。这里是商户
调本平台业务 API（/v1/merchant/*）的密钥：创建时生成明文并返回一次，之后
只回掩码；校验用 SHA-256，绝不明文落库、绝不明文回传。
"""
import hashlib
import secrets
from datetime import datetime
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.backend.domain.d4_openapi_models import MerchantApiKey
from thor_platform.db import get_db_for
from thor_platform.db_bindings import ERP
from thor.platform.platform_services.ratelimit import (RateLimitUnavailable,
                                              allow_distributed)
from MAPstore.services.shop_erp.audit import record_audit


router = APIRouter(prefix="/v1/erp/merchant-api-keys",
                   tags=["shop-erp-openapi"])
get_db_erp = get_db_for(ERP)
_erp_admin = require_role("owner", "admin")

KEY_PREFIX = "map_live_"
# This is deliberately an allow-list of *implemented* public capabilities.
# In particular, order.write is not safe to advertise until one idempotent
# contract spans order creation, inventory reservation, and payment; and
# customer.read belongs to the CRM API, which is not part of this surface.
_SCOPES = frozenset({"product.read", "order.read", "inventory.read",
                     "webhook.manage"})


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    scopes: list[str] = Field(default_factory=list)


def _hash_key(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def _mask(plain: str) -> str:
    if len(plain) < 12:
        return "••••"
    return plain[:8] + "••••" + plain[-4:]


def new_api_key_plain() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def _effective_scopes(scopes) -> list[str]:
    """Return only scopes that are currently implemented.

    Keys created by older releases may still carry scopes which have since
    been withdrawn.  Filtering at every read and authentication boundary is
    fail-closed for those stored rows without silently granting a capability
    just because it was present in historical JSON.
    """
    values = scopes if isinstance(scopes, (list, tuple, set, frozenset)) else []
    return [scope for scope in dict.fromkeys(str(value).strip()
                                              for value in values)
            if scope in _SCOPES]


def _public(row: MerchantApiKey) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "secret_masked": row.secret_masked,
        "scopes": _effective_scopes(row.scopes),
        "enabled": row.enabled,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at
        else None,
        "created_at": row.created_at.isoformat(),
    }


def _validate_scopes(scopes: list[str]) -> list[str]:
    out = list(dict.fromkeys(s.strip() for s in scopes if s.strip()))
    bad = [s for s in out if s not in _SCOPES]
    if bad:
        raise HTTPException(422, f"unknown scopes: {bad}")
    return out


@dataclass(frozen=True)
class MerchantContext:
    tenant_id: str
    key_id: str
    scopes: frozenset[str]


async def get_merchant_context(request: Request,
                               db=Depends(get_db_erp)) -> MerchantContext:
    """Authenticate a merchant Bearer key and apply the shared rate bucket."""
    auth = (request.headers.get("authorization") or "").split(" ", 1)
    if len(auth) != 2 or auth[0].lower() != "bearer":
        raise HTTPException(
            401, "merchant bearer token required",
            headers={"WWW-Authenticate": "Bearer"})
    row = await db.scalar(select(MerchantApiKey).where(
        MerchantApiKey.key_hash == _hash_key(auth[1]),
        MerchantApiKey.enabled.is_(True)))
    if row is None or not auth[1].startswith(KEY_PREFIX):
        raise HTTPException(
            401, "invalid merchant credentials",
            headers={"WWW-Authenticate": "Bearer"})
    await check_merchant_rate(
        request, tenant_id=row.tenant_id, key_id=row.id)
    row.last_used_at = datetime.utcnow()
    await db.commit()
    return MerchantContext(row.tenant_id, row.id,
                           frozenset(_effective_scopes(row.scopes)))


def require_merchant_scope(scope: str):
    async def dependency(ctx: MerchantContext = Depends(get_merchant_context)):
        if scope not in ctx.scopes:
            raise HTTPException(403, f"merchant scope required: {scope}")
        return ctx
    return dependency


async def verify_merchant_api_key(db, *, tenant_id: str,
                                  plain: str) -> MerchantApiKey | None:
    """校验商户 API Key；命中后刷新 last_used_at（由调用方 commit）。"""
    if not plain.startswith(KEY_PREFIX):
        return None
    row = await db.scalar(select(MerchantApiKey).where(
        MerchantApiKey.tenant_id == tenant_id,
        MerchantApiKey.key_hash == _hash_key(plain),
        MerchantApiKey.enabled.is_(True)))
    if row is not None:
        row.last_used_at = datetime.utcnow()
        # Keep callers that inspect the returned row fail-closed too.  The
        # assignment is in-memory and harmless if the caller does not commit;
        # an eventual commit also cleans withdrawn legacy scopes from storage.
        row.scopes = _effective_scopes(row.scopes)
    return row


async def check_merchant_rate(request: Request, *, tenant_id: str,
                              key_id: str, limit: int = 120,
                              window: float = 60.0) -> None:
    """按租户 + key + endpoint 的 Redis 共享桶做限流。"""
    key = f"merchant:{tenant_id}:{key_id}:{request.url.path}"
    try:
        allowed, retry_after = await allow_distributed(
            key, limit=limit, window=window)
    except RateLimitUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if not allowed:
        raise HTTPException(
            429, "rate limit exceeded",
            headers={"Retry-After": str(retry_after)})


@router.get("")
async def list_merchant_api_keys(auth: AuthContext = Depends(get_auth),
                                 db=Depends(get_db_erp)):
    rows = (await db.scalars(select(MerchantApiKey).where(
        MerchantApiKey.tenant_id == auth.tenant_id)
        .order_by(MerchantApiKey.created_at.desc()).limit(200))).all()
    return {"keys": [_public(r) for r in rows]}


@router.post("")
async def create_merchant_api_key(req: ApiKeyIn,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    plain = new_api_key_plain()
    row = MerchantApiKey(
        tenant_id=auth.tenant_id, name=req.name.strip(),
        key_hash=_hash_key(plain), key_prefix=plain[:8],
        secret_masked=_mask(plain), scopes=_validate_scopes(req.scopes))
    db.add(row)
    await db.flush()
    record_audit(db, auth, action="merchant_api_key.created",
                 entity_type="merchant_api_keys", entity_id=row.id,
                 after=_public(row))
    await db.commit()
    out = _public(row)
    out["plain_key"] = plain   # 唯一一次明文返回
    return out


@router.patch("/{key_id}")
async def set_merchant_api_key_enabled(key_id: str,
                                       enabled: bool = True,
                                       auth: AuthContext = Depends(
                                           _erp_admin),
                                       db=Depends(get_db_erp)):
    row = await db.scalar(select(MerchantApiKey).where(
        MerchantApiKey.id == key_id,
        MerchantApiKey.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "api key not found")
    row.enabled = enabled
    record_audit(db, auth, action="merchant_api_key.updated",
                 entity_type="merchant_api_keys", entity_id=row.id,
                 before={"enabled": not enabled}, after={"enabled": enabled})
    await db.commit()
    return _public(row)


@router.delete("/{key_id}")
async def revoke_merchant_api_key(key_id: str,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    row = await db.scalar(select(MerchantApiKey).where(
        MerchantApiKey.id == key_id,
        MerchantApiKey.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "api key not found")
    await db.delete(row)
    record_audit(db, auth, action="merchant_api_key.revoked",
                 entity_type="merchant_api_keys", entity_id=key_id)
    await db.commit()
    return {"ok": True}
