"""进程内 TTL 缓存（SEO/只读热点数据）。

- 零依赖内存实现，单进程部署可直接使用；多实例部署可替换为 Redis
  （app.infra.redis_client 提供 get_redis()），接口保持 get/set 不变。
- 用于商品列表/详情/分类页/sitemap 等只读查询，TTL 默认 60s，
  商品变更后最多 60s 内生效（SEO 页面可接受的时效）。
"""
import asyncio
import time
from typing import Any, Awaitable, Callable

_entries: dict[str, tuple[float, Any]] = {}
_lock = asyncio.Lock()


async def get(key: str) -> Any | None:
    """读取缓存；过期或不存在返回 None。"""
    async with _lock:
        item = _entries.get(key)
        if item is None:
            return None
        expire_at, value = item
        if time.monotonic() > expire_at:
            del _entries[key]
            return None
        return value


async def set(key: str, value: Any, ttl: float = 60.0) -> None:
    """写入缓存（默认 TTL 60 秒）。"""
    async with _lock:
        _entries[key] = (time.monotonic() + ttl, value)


async def clear() -> None:
    async with _lock:
        _entries.clear()


async def cached(key: str, ttl: float, fn: Callable[[], Awaitable[Any]]) -> Any:
    """缓存包装：命中返回缓存，未命中执行 fn 并写入。"""
    hit = await get(key)
    if hit is not None:
        return hit
    value = await fn()
    if value is not None:
        await set(key, value, ttl)
    return value
