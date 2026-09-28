"""simple_cache 定向失效测试（Redis 不可用时走进程内后端）。"""
import pytest

pytestmark = pytest.mark.asyncio


async def test_invalidate_prefix_only_matching():
    from MAPstore.core import cache as simple_cache

    await simple_cache.set("cat:list:t1:a", {"x": 1})
    await simple_cache.set("cat:list:t1:b", {"x": 2})
    await simple_cache.set("cat:tree:t1", {"x": 3})
    await simple_cache.set("other:key", {"x": 4})
    assert await simple_cache.get("cat:list:t1:a") == {"x": 1}

    await simple_cache.invalidate_prefix("cat:list:t1:")
    assert await simple_cache.get("cat:list:t1:a") is None
    assert await simple_cache.get("cat:list:t1:b") is None
    # 不匹配前缀的键不受影响
    assert await simple_cache.get("cat:tree:t1") == {"x": 3}
    assert await simple_cache.get("other:key") == {"x": 4}
