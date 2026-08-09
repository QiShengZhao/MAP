"""进程内基础频控（非分布式，仅单实例防护）。

用于导出/聚合类接口（如收入报表 CSV）的粗粒度防护：防止单个租户高频拉取。
真实多实例部署应改用 Redis 令牌桶；此处保持零依赖、可单测。
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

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
