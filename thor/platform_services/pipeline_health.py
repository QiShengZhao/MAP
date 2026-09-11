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
    # 3A2-6：domain-events Avro→JSON 桥接常驻模式（analytics/ingest/
    # domain_events_bridge.py）。心跳每 ≤30s 一次（HEARTBEAT_INTERVAL_SEC），
    # 用默认 HEARTBEAT_TTL 即可，不需要专属阈值。DOMAIN_EVENTS_BRIDGE_ENABLED
    # 默认关闭——关闭期间这个 key 会一直 stale，是预期状态，不是故障
    # （同下面 domain_events_shadow 一节的说明）。
    "domain_events_bridge",
    # 3A1-3：domain-events 影子对比调度（app/eventbus/
    # domain_events_shadow.py）。DOMAIN_EVENTS_SHADOW_REPORT_ENABLED 默认
    # 关闭——两个新 key 默认关闭期间会让 pipeline_status() 整体 status 落
    # 到 "degraded"（unhealthy>0，因为从未 beat 过）；这是刻意的可见性
    # 取舍（任务边界要求把新 job 注册进 PIPELINE_KEYS），提醒这两条通路
    # 存在但还没打开，而不是像 event_archiver 那样完全不出现在健康面板里。
    "domain_events_shadow",
    # 3A6-3：PG→Doris 批同步（analytics/ingest/pg_sync.py）心跳。原先
    # run_all() 单 job 失败只吞成返回 dict 里的 -1，调用方不读 dict 就完全
    # 看不到——接进这里之后，pg_sync_loop() 只在整轮全部 job 成功时才
    # beat，一旦有 job 失败就跳心跳，让失败在 TTL 到期后自然冒成这个面板
    # 上的 unhealthy，不用另开一条失败通道。
    "analytics_pg_sync",
    # 3A6-2 收尾项：Doris routine load 存活监控（analytics/ingest/
    # routine_load_monitor.py）。DROP TABLE 会把 routine load 置为 CANCELLED，
    # SHOW ROUTINE LOAD 看不到，因此需要单独监控。ROUTINE_LOAD_MONITOR_ENABLED
    # 默认开（与 GUARD_METRICS_TIMER_ENABLED 同一类属的止血项）。
    "doris_routine_load",
)
HEARTBEAT_TTL = 120  # 秒；超过视为失联
# 慢周期管道的专属失联阈值（默认 HEARTBEAT_TTL 只适合 ≤60s 周期的消费者/调度器）。
# outcome_settler 每 OUTCOME_SETTLER_INTERVAL_SEC(300s) 才 beat 一次——用默认 120s
# 会在两次 tick 之间反复闪 degraded（3A0-6 验收发现）。阈值 = 2×间隔 + 缓冲。
PIPELINE_TTLS: dict = {
    "outcome_settler": 660,
    # domain_events_shadow 每 DOMAIN_EVENTS_SHADOW_INTERVAL_SEC（默认
    # 3600s）才 beat 一次——同 outcome_settler 同一算法：2×间隔 + 缓冲。
    "domain_events_shadow": 7260,
    # analytics_pg_sync 每 ANALYTICS_PG_SYNC_INTERVAL_SEC（默认 60s）跑一轮
    # ``pg_sync_loop()``——同上公式：2×60 + 60s 缓冲，避免默认 120s（恰好
    # 等于 2×间隔、零缓冲）在正常调度抖动下偶发闪 degraded。
    "analytics_pg_sync": 180,
    # doris_routine_load 每 ROUTINE_LOAD_MONITOR_INTERVAL_SEC（默认 120s）
    # 跑一轮——同上公式：2×120 + 120s 缓冲。
    "doris_routine_load": 360,
}


# 管道 → 控制它是否运行的 settings 开关。关闭中的管道缺心跳是预期状态，
# 不该计入 unhealthy（见 pipeline_status 内注释）。没登记的管道视为常开。
_PIPELINE_FLAGS: dict = {
    "domain_events_bridge": "DOMAIN_EVENTS_BRIDGE_ENABLED",
    "domain_events_shadow": "DOMAIN_EVENTS_SHADOW_REPORT_ENABLED",
    "outcome_settler": "OUTCOME_SETTLER_ENABLED",
    "doris_routine_load": "ROUTINE_LOAD_MONITOR_ENABLED",
}


def _is_disabled(name: str) -> bool:
    flag = _PIPELINE_FLAGS.get(name)
    if not flag:
        return False
    try:
        from thor_platform.config import settings
        return not bool(getattr(settings, flag, True))
    except Exception:  # noqa: BLE001 — 取不到配置时按「常开」处理，宁可误报
        return False


def _key(name: str) -> str:
    return f"pipeline:heartbeat:{name}"


async def beat(name: str, redis=None) -> None:
    """写入心跳时间戳。"""
    if redis is None:
        from thor_platform.redis_client import get_redis
        redis = await get_redis()
    await redis.set(_key(name), str(time.time()),
                    ex=PIPELINE_TTLS.get(name, HEARTBEAT_TTL) * 3)


async def pipeline_status(redis=None) -> dict:
    """返回各管道心跳状态；stale=True 表示失联。"""
    if redis is None:
        from thor_platform.redis_client import get_redis
        redis = await get_redis()
    now = time.time()
    pipes = []
    unhealthy = 0
    disabled_count = 0
    for name in PIPELINE_KEYS:
        raw = await redis.get(_key(name))
        ts = float(raw) if raw else 0.0
        age = (now - ts) if ts else None
        ttl = PIPELINE_TTLS.get(name, HEARTBEAT_TTL)
        stale = ts == 0 or (age is not None and age > ttl)
        disabled = _is_disabled(name)
        # 关闭中的管道不算「失联」——否则默认关的新通路会让整体 status 永远
        # 是 degraded，健康面板失去信号价值（3A1-3/3A2-6 验收发现：两个默认关
        # 的 key 一进 PIPELINE_KEYS 就把面板钉死在 degraded）。关闭是预期状态，
        # 单独用 disabled 表达；一旦开启，缺心跳照常算失联。
        if stale and not disabled:
            unhealthy += 1
        if disabled:
            disabled_count += 1
        pipes.append({
            "name": name,
            "last_beat_at": ts or None,
            "age_seconds": round(age, 1) if age is not None else None,
            "stale": stale and not disabled,
            "disabled": disabled,
            "ok": disabled or not stale,
        })
    return {
        "pipelines": pipes,
        "unhealthy": unhealthy,
        "disabled": disabled_count,
        "healthy": len(pipes) - unhealthy - disabled_count,
        "status": "ok" if unhealthy == 0 else "degraded",
    }
