import asyncio

import httpx

from thor_platform.config import settings
from thor.platform.infra.service_client import PlatformClient
from MAPstore.services import shop_common


async def test_platform_read_rpc_retries_one_transient_failure(monkeypatch):
    attempts = 0

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httpx.ReadTimeout("cold authority")
            return httpx.Response(200, json={"tenant_id": "platform-1"})

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform")
    monkeypatch.setattr("thor.platform.infra.service_client.httpx.AsyncClient", FakeClient)
    monkeypatch.setattr("thor.platform.infra.service_client.asyncio.sleep", no_wait)
    assert await PlatformClient().platform_tenant_id(None) == "platform-1"
    assert attempts == 2


async def test_write_rpc_is_not_retried_by_transport(monkeypatch):
    attempts = 0

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("write response unknown")

    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform")
    monkeypatch.setattr("thor.platform.infra.service_client.httpx.AsyncClient", FakeClient)
    try:
        await PlatformClient().record_usage({"quantity": 1})
    except Exception:
        pass
    assert attempts == 1


async def test_tenant_id_cold_cache_uses_single_flight(monkeypatch):
    calls = 0
    gate = asyncio.Event()
    cache = {}

    async def cache_get(key):
        return cache.get(key)

    async def cache_set(key, value, _ttl):
        cache[key] = value

    async def load():
        nonlocal calls
        calls += 1
        await gate.wait()
        return "platform-1"

    monkeypatch.setattr(shop_common, "_cache_get", cache_get)
    monkeypatch.setattr(shop_common, "_cache_set", cache_set)
    shop_common._shopid_locks.clear()
    tasks = [asyncio.create_task(shop_common._cached_id("ptid", load))
             for _ in range(12)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*tasks) == ["platform-1"] * 12
    assert calls == 1
