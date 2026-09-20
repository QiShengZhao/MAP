"""Short-lived, tenant/operator-bound context for high-risk service RPCs."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import Header, HTTPException, Request

from thor_platform.config import settings


INTERNAL_SERVICE_HEADER = "X-Internal-Service"
INTERNAL_TENANT_HEADER = "X-Internal-Tenant"
INTERNAL_OPERATOR_HEADER = "X-Internal-Operator"
INTERNAL_ISSUED_AT_HEADER = "X-Internal-Issued-At"
INTERNAL_NONCE_HEADER = "X-Internal-Nonce"
INTERNAL_SIGNATURE_HEADER = "X-Internal-Signature"
INTERNAL_CONTEXT_MAX_SKEW_SECONDS = 300
_ALLOWED_AFTER_SALES_SERVICE = "shop-erp"
_NONCE_CACHE_LIMIT = 10000
_used_nonces: OrderedDict[str, int] = OrderedDict()
_nonce_lock = threading.Lock()


@dataclass(frozen=True)
class InternalServiceContext:
    service: str
    tenant_id: str
    operator_id: str
    issued_at: int
    nonce: str


def _canonical(*, service: str, tenant_id: str, operator_id: str,
               issued_at: int, nonce: str, method: str, path: str) -> bytes:
    return "\n".join((
        "map-internal-context-v1", service, tenant_id, operator_id,
        str(issued_at), nonce, method.upper(), path,
    )).encode("utf-8")


def build_internal_context_headers(*, method: str, path: str,
                                   tenant_id: str, operator_id: str,
                                   service: str = _ALLOWED_AFTER_SALES_SERVICE,
                                   now: int | None = None,
                                   nonce: str | None = None) -> dict[str, str]:
    tenant = str(tenant_id or "").strip()
    operator = str(operator_id or "").strip()
    if not tenant or len(tenant) > 128 or not operator or len(operator) > 128:
        raise ValueError("tenant_id and operator_id are required")
    issued_at = int(time.time() if now is None else now)
    context_nonce = nonce or secrets.token_hex(16)
    payload = _canonical(service=service, tenant_id=tenant,
                         operator_id=operator, issued_at=issued_at,
                         nonce=context_nonce, method=method, path=path)
    signature = hmac.new(settings.INTERNAL_TOKEN.encode("utf-8"), payload,
                         hashlib.sha256).hexdigest()
    return {
        INTERNAL_SERVICE_HEADER: service,
        INTERNAL_TENANT_HEADER: tenant,
        INTERNAL_OPERATOR_HEADER: operator,
        INTERNAL_ISSUED_AT_HEADER: str(issued_at),
        INTERNAL_NONCE_HEADER: context_nonce,
        INTERNAL_SIGNATURE_HEADER: signature,
    }


def _consume_nonce(service: str, nonce: str, now: int) -> bool:
    key = f"{service}:{nonce}"
    with _nonce_lock:
        for item, expires in list(_used_nonces.items()):
            if expires <= now:
                _used_nonces.pop(item, None)
        if key in _used_nonces:
            return False
        _used_nonces[key] = now + INTERNAL_CONTEXT_MAX_SKEW_SECONDS
        while len(_used_nonces) > _NONCE_CACHE_LIMIT:
            _used_nonces.popitem(last=False)
        return True


def verify_after_sales_internal(
        request: Request,
        x_internal_token: str = Header(default=""),
        x_internal_service: str = Header(default=""),
        x_internal_tenant: str = Header(default=""),
        x_internal_operator: str = Header(default=""),
        x_internal_issued_at: str = Header(default=""),
        x_internal_nonce: str = Header(default=""),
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
    expected = hmac.new(
        settings.INTERNAL_TOKEN.encode("utf-8"),
        _canonical(service=x_internal_service, tenant_id=tenant,
                   operator_id=operator, issued_at=issued_at, nonce=nonce,
                   method=request.method, path=request.url.path),
        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_internal_signature or ""):
        raise HTTPException(401, "invalid internal context")
    if not _consume_nonce(x_internal_service, nonce, now):
        raise HTTPException(401, "replayed internal context")
    return InternalServiceContext(
        service=x_internal_service, tenant_id=tenant,
        operator_id=operator, issued_at=issued_at, nonce=nonce)
