"""Commerce rate limiting must not load Thor implementation modules."""
import ast
import asyncio
from pathlib import Path

import pytest

from MAPstore.core import security


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_rate_limit_callers_import_only_commerce_core():
    for relative in (
        "MAPstore/services/shop_erp/openapi.py",
        "MAPstore/services/shop_erp/api.py",
    ):
        tree = ast.parse((ROOT / relative).read_text())
        imports = [node.module for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom)]
        assert not any(module and module.startswith("thor.")
                       and "ratelimit" in module for module in imports)


def test_commerce_distributed_limiter_is_scoped_and_returns_retry_ttl(monkeypatch):
    class Redis:
        async def incr(self, key):
            self.key = key
            return 3

        async def expire(self, key, seconds):
            self.expiry = (key, seconds)

        async def ttl(self, key):
            return 17

    redis = Redis()
    monkeypatch.setattr(security, "get_redis", lambda: _resolved(redis))
    allowed, retry = asyncio.run(security.allow_distributed(
        "merchant:tenant:key:/v1/catalog", limit=2, window=60))

    assert allowed is False
    assert retry == 17
    assert redis.key == "commerce:rl:merchant:tenant:key:/v1/catalog"


async def _resolved(value):
    return value


def test_commerce_distributed_limiter_fails_closed_on_redis_outage(monkeypatch):
    async def unavailable():
        raise OSError("redis offline")

    monkeypatch.setattr(security.settings, "ENV", "production")
    monkeypatch.setattr(security, "get_redis", unavailable)
    with pytest.raises(security.RateLimitUnavailable):
        asyncio.run(security.allow_distributed("merchant:k", limit=1))


def test_commerce_process_local_limiter_enforces_window_limit(monkeypatch):
    security._local_buckets.clear()
    assert security.allow("report:tenant-a", limit=1) is True
    assert security.allow("report:tenant-a", limit=1) is False
