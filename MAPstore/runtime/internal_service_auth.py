"""Commerce-owned signed, tenant/operator-bound context for ERP→Order RPCs."""
from __future__ import annotations

from dataclasses import dataclass
import asyncio
import hashlib
import hmac
import secrets
import time

from fastapi import Header, HTTPException, Request
from redis.exceptions import RedisError

from thor_platform.config import settings
from MAPstore.core.after_sales_security import get_replay_redis, signing_key


INTERNAL_SERVICE_HEADER = "X-Internal-Service"
INTERNAL_TENANT_HEADER = "X-Internal-Tenant"
INTERNAL_OPERATOR_HEADER = "X-Internal-Operator"
INTERNAL_ISSUED_AT_HEADER = "X-Internal-Issued-At"
INTERNAL_NONCE_HEADER = "X-Internal-Nonce"
INTERNAL_SIGNATURE_HEADER = "X-Internal-Signature"
INTERNAL_AMOUNT_HEADER = "X-Internal-Amount-Cents"
INTERNAL_CONTEXT_MAX_SKEW_SECONDS = 300
_ALLOWED_AFTER_SALES_SERVICE = "shop-erp"
_NONCE_TTL_SECONDS = 2 * INTERNAL_CONTEXT_MAX_SKEW_SECONDS + 1


@dataclass(frozen=True)
class InternalServiceContext:
    service: str
    tenant_id: str
    operator_id: str
    issued_at: int
    nonce: str
    amount_cents: int | None = None


def _canonical(*, service: str, tenant_id: str, operator_id: str,
               issued_at: int, nonce: str, method: str, path: str,
               amount_cents: int | None = None) -> bytes:
    fields = [
        "map-internal-context-v2" if amount_cents is not None
        else "map-internal-context-v1",
        service, tenant_id, operator_id, str(issued_at), nonce,
        method.upper(), path,
    ]
    if amount_cents is not None:
        fields.append(str(amount_cents))
    return "\n".join(fields).encode("utf-8")


def build_internal_context_headers(*, method: str, path: str,
                                   tenant_id: str, operator_id: str,
                                   service: str = _ALLOWED_AFTER_SALES_SERVICE,
                                   now: int | None = None,
                                   nonce: str | None = None,
                                   amount_cents: int | None = None) -> dict[str, str]:
    tenant = str(tenant_id or "").strip()
    operator = str(operator_id or "").strip()
    if not tenant or len(tenant) > 128 or not operator or len(operator) > 128:
        raise ValueError("tenant_id and operator_id are required")
    if amount_cents is not None and (type(amount_cents) is not int or amount_cents < 0):
        raise ValueError("amount_cents must be a non-negative integer")
    issued_at = int(time.time() if now is None else now)
    context_nonce = nonce or secrets.token_hex(16)
    payload = _canonical(service=service, tenant_id=tenant,
                         operator_id=operator, issued_at=issued_at,
                         nonce=context_nonce, method=method, path=path,
                         amount_cents=amount_cents)
    signature = hmac.new(signing_key(settings.INTERNAL_TOKEN), payload,
                         hashlib.sha256).hexdigest()
    headers = {
        INTERNAL_SERVICE_HEADER: service,
        INTERNAL_TENANT_HEADER: tenant,
        INTERNAL_OPERATOR_HEADER: operator,
        INTERNAL_ISSUED_AT_HEADER: str(issued_at),
        INTERNAL_NONCE_HEADER: context_nonce,
        INTERNAL_SIGNATURE_HEADER: signature,
    }
    if amount_cents is not None:
        headers[INTERNAL_AMOUNT_HEADER] = str(amount_cents)
    return headers


async def _consume_nonce(service: str, nonce: str) -> bool:
    """Atomically reject replay across every Order replica; never fall back local."""
    digest = hashlib.sha256(f"{service}:{nonce}".encode("utf-8")).hexdigest()
    try:
        redis = await get_replay_redis()
        return bool(await asyncio.wait_for(
            redis.set(f"commerce:internal:after-sales:v1:{digest}", "1",
                      nx=True, ex=_NONCE_TTL_SECONDS), timeout=2.0))
    except (RedisError, OSError, TimeoutError) as exc:
        raise HTTPException(503, "internal replay store unavailable") from exc


async def verify_after_sales_internal(
        request: Request,
        x_internal_token: str = Header(default=""),
        x_internal_service: str = Header(default=""),
        x_internal_tenant: str = Header(default=""),
        x_internal_operator: str = Header(default=""),
        x_internal_issued_at: str = Header(default=""),
        x_internal_nonce: str = Header(default=""),
        x_internal_amount_cents: str = Header(default=""),
        x_internal_signature: str = Header(default="")) -> InternalServiceContext:
    """Verify the signed ERP context used by refund/return decision RPCs."""
    if not hmac.compare_digest(x_internal_token or "", settings.INTERNAL_TOKEN):
        raise HTTPException(403, "forbidden")
    if x_internal_service != _ALLOWED_AFTER_SALES_SERVICE:
        raise HTTPException(403, "forbidden")
    tenant = (x_internal_tenant or "").strip()
    operator = (x_internal_operator or "").strip()
    nonce = (x_internal_nonce or "").strip()
    if (not tenant or len(tenant) > 128 or not operator or len(operator) > 128
            or len(nonce) < 16 or len(nonce) > 128):
        raise HTTPException(403, "forbidden")
    try:
        issued_at = int(x_internal_issued_at)
    except (TypeError, ValueError):
        raise HTTPException(401, "invalid internal context")
    now = int(time.time())
    if abs(now - issued_at) > INTERNAL_CONTEXT_MAX_SKEW_SECONDS:
        raise HTTPException(401, "expired internal context")
    amount_cents = None
    if x_internal_amount_cents:
        try:
            amount_cents = int(x_internal_amount_cents)
        except ValueError:
            raise HTTPException(401, "invalid internal context") from None
        if amount_cents < 0 or str(amount_cents) != x_internal_amount_cents:
            raise HTTPException(401, "invalid internal context")
    expected = hmac.new(
        signing_key(settings.INTERNAL_TOKEN),
        _canonical(service=x_internal_service, tenant_id=tenant,
                   operator_id=operator, issued_at=issued_at, nonce=nonce,
                   method=request.method, path=request.url.path,
                   amount_cents=amount_cents),
        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_internal_signature or ""):
        raise HTTPException(401, "invalid internal context")
    if not await _consume_nonce(x_internal_service, nonce):
        raise HTTPException(401, "replayed internal context")
    return InternalServiceContext(
        service=x_internal_service, tenant_id=tenant,
        operator_id=operator, issued_at=issued_at, nonce=nonce,
        amount_cents=amount_cents)
