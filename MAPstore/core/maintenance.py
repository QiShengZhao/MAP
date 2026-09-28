"""Commerce-only distributed lease and cooldown for owner maintenance ticks."""
from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable
from typing import TypeVar

from MAPstore.core.redis_client import get_redis


T = TypeVar("T")
_JOB_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


async def run_owned_maintenance(
        name: str, work: Callable[[], Awaitable[T]], *,
        interval_seconds: int, lease_seconds: int = 900,
        redis=None) -> T | None:
    """Run one job per interval across replicas, or fail closed.

    A bounded work deadline is shorter than the lease, so another replica
    cannot start while the previous worker is still executing. A failed tick
    does not consume the cooldown; the next tick can retry. Owner mutations
    themselves retain their idempotency/transaction guards.
    """
    if (not _JOB_NAME.fullmatch(name) or interval_seconds < 1
            or lease_seconds < 3):
        raise ValueError("invalid Commerce maintenance schedule")
    redis = redis if redis is not None else await get_redis()
    lock = f"commerce:maintenance:lock:{name}"
    cooldown = f"commerce:maintenance:cooldown:{name}"
    token = secrets.token_hex(16)
    if not await redis.set(lock, token, nx=True, ex=lease_seconds):
        return None
    try:
        if await redis.exists(cooldown):
            return None
        result = await asyncio.wait_for(work(), timeout=lease_seconds - 2)
        await redis.set(cooldown, "1", ex=interval_seconds)
        return result
    finally:
        await redis.eval(_RELEASE, 1, lock, token)
