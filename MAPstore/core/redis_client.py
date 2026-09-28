"""Commerce-owned asynchronous Redis client factory.

The URL is intentionally read only from ``COMMERCE_REDIS_URL``. Some staged
deployments may explicitly configure the same Redis database as the legacy
identity service until Commerce owns token revocation end-to-end.
"""
from __future__ import annotations

import redis.asyncio as redis

from MAPstore.core.config import CommerceSettings, settings


def create_redis_client(config: CommerceSettings | None = None):
    config = config or settings
    url = config.COMMERCE_REDIS_URL.strip()
    if not url:
        raise RuntimeError("COMMERCE_REDIS_URL is required")
    return redis.from_url(url, decode_responses=True, max_connections=50)


_client = None


async def get_redis():
    """Return the process-wide client, constructing it on first use."""
    global _client
    if _client is None:
        _client = create_redis_client()
    return _client


class _RedisClientProxy:
    """Keep direct async command usage without eager connection creation."""

    async def publish(self, *args, **kwargs):
        return await (await get_redis()).publish(*args, **kwargs)

    async def get(self, *args, **kwargs):
        return await (await get_redis()).get(*args, **kwargs)

    async def set(self, *args, **kwargs):
        return await (await get_redis()).set(*args, **kwargs)

    async def ping(self, *args, **kwargs):
        return await (await get_redis()).ping(*args, **kwargs)

    async def aclose(self):
        client = await get_redis()
        await client.aclose()


redis_client = _RedisClientProxy()
