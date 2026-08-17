"""管道存活心跳：异步消费者定期写 Redis，overview/观测 API 据此告警。"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("observability.pipeline")

PIPELINE_KEYS = (
    "event-relay",
    "audit-writer",
    "risk-consumer",
    "scheduler",
    "outcome_settler",  # lane P 3A0-5：结算器心跳（写入在 settler，此处仅展示注册）
)
HEARTBEAT_TTL = 120  # 秒；超过视为失联
# 慢周期管道的专属失联阈值（默认 HEARTBEAT_TTL 只适合 ≤60s 周期的消费者/调度器）。
# outcome_settler 每 OUTCOME_SETTLER_INTERVAL_SEC(300s) 才 beat 一次——用默认 120s
# 会在两次 tick 之间反复闪 degraded（3A0-6 验收发现）。阈值 = 2×间隔 + 缓冲。
PIPELINE_TTLS: dict = {
    "outcome_settler": 660,
}


def _key(name: str) -> str:
    return f"pipeline:heartbeat:{name}"


async def beat(name: str, redis=None) -> None:
    """写入心跳时间戳。"""
    if redis is None:
        from app.infra.redis_client import get_redis
        redis = await get_redis()
    await redis.set(_key(name), str(time.time()),
                    ex=PIPELINE_TTLS.get(name, HEARTBEAT_TTL) * 3)


async def pipeline_status(redis=None) -> dict:
    """返回各管道心跳状态；stale=True 表示失联。"""
    if redis is None:
        from app.infra.redis_client import get_redis
        redis = await get_redis()
    now = time.time()
    pipes = []
    unhealthy = 0
    for name in PIPELINE_KEYS:
        raw = await redis.get(_key(name))
        ts = float(raw) if raw else 0.0
        age = (now - ts) if ts else None
        ttl = PIPELINE_TTLS.get(name, HEARTBEAT_TTL)
        stale = ts == 0 or (age is not None and age > ttl)
        if stale:
            unhealthy += 1
        pipes.append({
            "name": name,
            "last_beat_at": ts or None,
            "age_seconds": round(age, 1) if age is not None else None,
            "stale": stale,
            "ok": not stale,
        })
    return {
        "pipelines": pipes,
        "unhealthy": unhealthy,
        "healthy": len(pipes) - unhealthy,
        "status": "ok" if unhealthy == 0 else "degraded",
    }
