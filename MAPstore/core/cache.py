"""Commerce-owned TTL cache backed by the Commerce Redis client.

The Redis prefix is application-scoped so Commerce never reads or invalidates
Thor cache entries, even when an operator temporarily points both clients at
the same Redis database during migration.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

_PREFIX = "commerce:cache:"
_entries: dict[str, tuple[float, Any]] = {}
_lock = asyncio.Lock()


def _backend() -> Any | None:
    try:
        from MAPstore.core.redis_client import redis_client
        return redis_client
    except Exception:
        return None


async def get(key: str) -> Any | None:
    redis = _backend()
    if redis is not None:
        try:
            raw = await redis.get(_PREFIX + key)
            return json.loads(raw) if raw is not None else None
        except Exception:
            pass
    async with _lock:
        item = _entries.get(key)
        if item is None:
            return None
        expires_at, value = item
        if time.monotonic() > expires_at:
            del _entries[key]
            return None
        return value


async def set(key: str, value: Any, ttl: float = 60.0) -> None:
    redis = _backend()
    if redis is not None:
        try:
            await redis.set(_PREFIX + key, json.dumps(value), ex=int(ttl))
            return
        except Exception:
            pass
    async with _lock:
        _entries[key] = (time.monotonic() + ttl, value)


async def clear() -> None:
    redis = _backend()
    if redis is not None:
        try:
            keys = await redis.keys(_PREFIX + "*")
            if keys:
                await redis.delete(*keys)
            return
        except Exception:
            pass
    async with _lock:
        _entries.clear()


async def invalidate_prefix(prefix: str) -> None:
    redis = _backend()
    if redis is not None:
        try:
            keys = await redis.keys(_PREFIX + prefix + "*")
            if keys:
                await redis.delete(*keys)
            return
        except Exception:
            pass
    async with _lock:
        for key in [key for key in _entries if key.startswith(prefix)]:
            del _entries[key]


async def cached(key: str, ttl: float,
                 fn: Callable[[], Awaitable[Any]]) -> Any:
    value = await get(key)
    if value is not None:
        return value
    value = await fn()
    if value is not None:
        await set(key, value, ttl)
    return value
