"""TTL 缓存（SEO / 商城只读热点数据）。

- 优先 Redis（app.infra.redis_client）：多 worker / 多实例共享，商品列表
  缓存不因 worker 轮询而 miss（跨太平洋 Neon 查询单次可达数秒）。
- Redis 不可用时降级进程内内存实现（单进程部署 / 测试环境无 Redis）。
- 接口 get/set/clear/cached 不变；值经 JSON 序列化（dict/list/标量）。
"""
import asyncio
import json
import time
from typing import Any, Awaitable, Callable

_PREFIX = "map:cache:"

# 进程内降级后端（Redis 不可用 / 测试环境）
_entries: dict[str, tuple[float, Any]] = {}
_lock = asyncio.Lock()


def _backend() -> Any | None:
    """取 Redis 客户端；连接失败（未配置 / 测试环境）返回 None 走内存。"""
    try:
        from thor_platform.redis_client import redis_client
        return redis_client
    except Exception:
        return None


async def get(key: str) -> Any | None:
    """读取缓存；过期或不存在返回 None。"""
    r = _backend()
    if r is not None:
        try:
            raw = await r.get(_PREFIX + key)
            return json.loads(raw) if raw is not None else None
        except Exception:
            pass  # Redis 异常降级内存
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
    r = _backend()
    if r is not None:
        try:
            await r.set(_PREFIX + key, json.dumps(value), ex=int(ttl))
            return
        except Exception:
            pass  # Redis 异常降级内存
    async with _lock:
        _entries[key] = (time.monotonic() + ttl, value)


async def clear() -> None:
    """清空缓存（内存后端）；Redis 后端清空本前缀。"""
    r = _backend()
    if r is not None:
        try:
            keys = await r.keys(_PREFIX + "*")
            if keys:
                await r.delete(*keys)
            return
        except Exception:
            pass
    async with _lock:
        _entries.clear()


async def invalidate_prefix(prefix: str) -> None:
    """定向失效：删除键名以 prefix 开头的缓存条目（不含 map:cache: 前缀）。

    Redis 后端跨实例共享、删除即时生效；内存后端按进程前缀清理。
    """
    r = _backend()
    if r is not None:
        try:
            keys = await r.keys(_PREFIX + prefix + "*")
            if keys:
                await r.delete(*keys)
            return
        except Exception:
            pass  # Redis 异常降级内存
    async with _lock:
        for k in [k for k in list(_entries) if k.startswith(prefix)]:
            del _entries[k]


async def cached(key: str, ttl: float, fn: Callable[[], Awaitable[Any]]) -> Any:
    """缓存包装：命中返回缓存，未命中执行 fn 并写入。"""
    hit = await get(key)
    if hit is not None:
        return hit
    value = await fn()
    if value is not None:
        await set(key, value, ttl)
    return value
