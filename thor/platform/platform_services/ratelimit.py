"""进程内基础频控（非分布式，仅单实例防护）。

用于导出/聚合类接口（如收入报表 CSV）的粗粒度防护：防止单个租户高频拉取。
真实多实例部署应改用 Redis 令牌桶；此处保持零依赖、可单测。
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from thor_platform.config import settings
from thor_platform.redis_client import redis_client


class RateLimitUnavailable(RuntimeError):
    """Redis is unavailable for a production rate-limit decision."""

_WINDOW = 60.0  # 滑动窗口（秒）
_buckets: dict[str, deque] = defaultdict(deque)


def allow(key: str, limit: int = 60, window: float = _WINDOW) -> bool:
    """滑动窗口限流：窗口内请求数 < limit 才放行。返回 True=通过。"""
    now = time.monotonic()
    dq = _buckets[key]
    while dq and now - dq[0] > window:
        dq.popleft()
    if len(dq) >= limit:
        return False
    dq.append(now)
    return True


async def allow_distributed(key: str, limit: int = 60,
                            window: float = _WINDOW) -> tuple[bool, int]:
    """Redis-backed counter shared by all workers; returns (allowed, retry)."""
    try:
        count = int(await redis_client.incr(key))
        if count == 1:
            await redis_client.expire(key, max(1, int(window)))
        if count <= limit:
            return True, 0
        ttl = int(await redis_client.ttl(key))
        return False, max(1, ttl)
    except Exception as exc:  # noqa: BLE001
        if settings.ENV == "test":
            return allow(key, limit=limit, window=window), int(window)
        raise RateLimitUnavailable("Redis rate limiter unavailable") from exc
