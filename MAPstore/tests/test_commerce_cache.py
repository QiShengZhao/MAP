import json

import pytest


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value

    async def keys(self, pattern):
        prefix = pattern.removesuffix("*")
        return [key for key in self.values if key.startswith(prefix)]

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)


@pytest.mark.asyncio
async def test_commerce_cache_uses_its_own_redis_namespace(monkeypatch):
    from MAPstore.core import redis_client
    from MAPstore.core import cache

    backend = FakeRedis()
    monkeypatch.setattr(redis_client, "redis_client", backend)

    await cache.set("shopid:slug:one", {"tenant_id": "t-1"}, ttl=30)

    assert set(backend.values) == {"commerce:cache:shopid:slug:one"}
    assert json.loads(backend.values["commerce:cache:shopid:slug:one"]) == {
        "tenant_id": "t-1"}
    assert await cache.get("shopid:slug:one") == {"tenant_id": "t-1"}


@pytest.mark.asyncio
async def test_commerce_cache_prefix_invalidation_cannot_delete_legacy_or_other_keys(
        monkeypatch):
    from MAPstore.core import redis_client
    from MAPstore.core import cache

    backend = FakeRedis()
    backend.values.update({
        "commerce:cache:shopid:slug:one": json.dumps("one"),
        "commerce:cache:shopid:uuid:two": json.dumps("two"),
        "commerce:cache:other:value": json.dumps("other"),
        "map:cache:shopid:slug:legacy": json.dumps("legacy"),
    })
    monkeypatch.setattr(redis_client, "redis_client", backend)

    await cache.invalidate_prefix("shopid:")

    assert backend.values == {
        "commerce:cache:other:value": json.dumps("other"),
        "map:cache:shopid:slug:legacy": json.dumps("legacy"),
    }


@pytest.mark.asyncio
async def test_commerce_cached_computes_once_and_respects_clear(monkeypatch):
    from MAPstore.core import redis_client
    from MAPstore.core import cache

    backend = FakeRedis()
    monkeypatch.setattr(redis_client, "redis_client", backend)
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        return {"items": [1, 2]}

    assert await cache.cached("catalog:list", 45, load) == {"items": [1, 2]}
    assert await cache.cached("catalog:list", 45, load) == {"items": [1, 2]}
    assert calls == 1

    await cache.clear()
    assert backend.values == {}
