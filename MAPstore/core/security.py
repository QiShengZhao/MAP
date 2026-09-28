"""Commerce-owned HTTP security middleware and Redis-backed rate limits."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from fastapi import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from MAPstore.core.config import settings
from MAPstore.core.redis_client import get_redis


log = logging.getLogger("commerce.security.rate_limit")
_RATE_WINDOW_SECONDS = 60.0
_local_buckets: dict[str, deque[float]] = defaultdict(deque)


class RateLimitUnavailable(RuntimeError):
    """Raised when a distributed Commerce rate-limit decision is unavailable."""


def allow(key: str, limit: int = 60,
          window: float = _RATE_WINDOW_SECONDS) -> bool:
    """Commerce-owned process-local sliding window for legacy call sites."""
    now = time.monotonic()
    bucket = _local_buckets[key]
    while bucket and now - bucket[0] > window:
        bucket.popleft()
    if len(bucket) >= limit:
        return False
    bucket.append(now)
    return True


async def allow_distributed(key: str, limit: int = 60,
                            window: float = _RATE_WINDOW_SECONDS) -> tuple[bool, int]:
    """Commerce Redis fixed-window limiter; keys never overlap Thor namespaces."""
    commerce_key = (key if key.startswith("commerce:rl:")
                    else f"commerce:rl:{key}")
    try:
        redis = await get_redis()
        count = int(await redis.incr(commerce_key))
        if count == 1:
            await redis.expire(commerce_key, max(1, int(window)))
        if count <= limit:
            return True, 0
        ttl = int(await redis.ttl(commerce_key))
        return False, max(1, ttl)
    except Exception as exc:  # noqa: BLE001 - fail closed in production
        if settings.ENV == "test":
            return allow(commerce_key, limit=limit, window=window), int(window)
        raise RateLimitUnavailable("Commerce rate limiter unavailable") from exc


def _csp() -> str:
    directives: dict[str, list[str]] = {
        "default-src": ["'self'"],
        "script-src": ["'self'", "'unsafe-inline'"],
        "style-src": ["'self'", "'unsafe-inline'", "https://fonts.googleapis.com"],
        "font-src": ["'self'", "data:", "https://fonts.gstatic.com"],
        "connect-src": ["'self'"],
        "img-src": ["'self'", "data:"],
        "frame-ancestors": ["'none'"],
    }
    frame = settings.COMMERCE_NEWAPI_PUBLIC_URL.strip().rstrip("/")
    if frame:
        directives["frame-src"] = ["'self'", frame]
    if settings.COMMERCE_GA_MEASUREMENT_ID.strip():
        directives["script-src"].append("https://www.googletagmanager.com")
        directives["connect-src"] += [
            "https://www.google-analytics.com",
            "https://stats.g.doubleclick.net",
        ]
        directives["img-src"].append("https://www.google-analytics.com")
    return "; ".join(
        f"{name} {' '.join(values)}" for name, values in directives.items())


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": _csp(),
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _storefront_preview_frame_csp() -> str:
    ancestors = " ".join(settings.COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS)
    return _csp().replace("frame-ancestors 'none'", f"frame-ancestors {ancestors}")


def _is_storefront_preview_frame(request: Request, response: Response) -> bool:
    prefix = "/v1/shop/storefront/previews/"
    return (response.status_code == 200
            and response.headers.get("content-type", "").startswith("text/html")
            and request.url.path.startswith(prefix)
            and request.url.path.endswith("/frame"))


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        headers = SECURITY_HEADERS.copy()
        preview = _is_storefront_preview_frame(request, response)
        if preview:
            headers.pop("X-Frame-Options")
            headers["Content-Security-Policy"] = _storefront_preview_frame_csp()
        for name, value in headers.items():
            response.headers.setdefault(name, value)
        if preview and "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
        if settings.ENV == "production":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=63072000; includeSubDomains; preload")
        return response


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > settings.MAX_BODY_BYTES:
            return JSONResponse({"detail": "payload too large"}, status_code=413)
        return await call_next(request)


_RATE_LUA = """
local key, now, window, limit = KEYS[1], tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local n = redis.call('ZCARD', key)
if n >= limit then return 0 end
redis.call('ZADD', key, now, now .. '-' .. math.random(1000000))
redis.call('EXPIRE', key, math.ceil(window / 1000) + 1)
return 1
"""


def _parse(rule: str) -> tuple[int, int]:
    count, unit = rule.split("/")
    return int(count), {"second": 1000, "minute": 60_000,
                        "hour": 3_600_000}[unit]


async def rate_limit(request: Request, rule: str | None = None,
                     key_suffix: str = "") -> None:
    limit, window_ms = _parse(rule or settings.COMMERCE_RATE_LIMIT_DEFAULT)
    identity = (getattr(request.state, "tenant_id", None)
                or (request.client.host if request.client else "unknown"))
    try:
        redis = await get_redis()
        allowed = await redis.eval(
            _RATE_LUA, 1,
            f"commerce:rl:{identity}:{request.url.path}:{key_suffix}",
            int(time.time() * 1000), window_ms, limit)
    except Exception as exc:  # noqa: BLE001 - fail closed without leaking DSNs
        log.warning("rate limit dependency unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "rate limiting unavailable") from exc
    if not allowed:
        raise HTTPException(
            status_code=429, detail="rate limit exceeded",
            headers={"Retry-After": str(window_ms // 1000)})
