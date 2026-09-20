"""3A6-2 收尾项：routine load 存活监控（堵 DROP TABLE 静默废掉 job 的缺口）。

Doris routine load 在表被 DROP 后会被置为 CANCELLED，但 SHOW ROUTINE LOAD
（不带 ALL）看不到 CANCELLED 的 job，于是表面"一切正常"实际该表断流。

本监控常驻循环，周期调用 status_all() 获取全部 job 状态（含 CANCELLED），
按 Name 去重后判定健康状态：
- 全部 RUNNING/NEED_SCHEDULE → beat("doris_routine_load")
- 有任何 CANCELLED/PAUSED → 不 beat，log.error 列出有问题的 job
- STOPPED（人为停止）→ beat 仍被调用，但记 log.warning 提醒

写法参考 app/analytics/ingest/pg_sync.py（异步循环 + 心跳桥接模式）。
"""
from __future__ import annotations

import asyncio
import logging
import os

from thor.analytics.ingest import routine_load
from thor.platform_services.pipeline_health import beat

log = logging.getLogger("analytics.routine_load_monitor")

ROUTINE_LOAD_MONITOR_INTERVAL_SEC = int(
    os.environ.get("ROUTINE_LOAD_MONITOR_INTERVAL_SEC", "120"))


async def _routine_load_monitor_tick() -> None:
    """一次完整的「获取状态 + 判定健康 + 心跳」。

    去重后的状态判定规则：
    - State ∈ {RUNNING, NEED_SCHEDULE} for all jobs → healthy，beat
    - any job in {CANCELLED, PAUSED} → unhealthy，不 beat，log.error
    - any job in {STOPPED}（去重后仍 STOPPED = 人为停止且未重建） → log.warning，
      beat 仍被调用（值得提醒但不是断流事故）

    Doris 连接失败 → log.exception，不 beat，下轮继续（容错写法同 pg_sync）。
    """
    try:
        jobs = routine_load.status_all()
    except Exception:  # noqa: BLE001
        log.exception("routine_load_monitor: failed to fetch status_all()")
        return

    # 按状态分类
    problematic = []  # CANCELLED/PAUSED
    stopped = []      # STOPPED
    running = []      # RUNNING/NEED_SCHEDULE

    for job in jobs:
        name = job.get("Name", "unknown")
        state = job.get("State", "unknown")

        if state in ("CANCELLED", "PAUSED"):
            problematic.append((name, state))
        elif state == "STOPPED":
            stopped.append((name, state))
        elif state in ("RUNNING", "NEED_SCHEDULE"):
            running.append((name, state))
        else:
            # 未知状态也当作异常
            problematic.append((name, state))

    # 判定和报告
    if problematic:
        log.error(
            "routine_load_monitor: %d/%d job(s) unhealthy: %s "
            "— withholding heartbeat",
            len(problematic), len(jobs),
            [(n, s) for n, s in problematic])
        return

    if stopped:
        log.warning(
            "routine_load_monitor: %d job(s) stopped (human-paused, "
            "not auto-recovered): %s",
            len(stopped), [(n, s) for n, s in stopped])

    # 全部健康或仅有 STOPPED，beat
    try:
        await beat("doris_routine_load")
    except Exception:  # noqa: BLE001 — 心跳失败不该打断监控本身
        log.exception("routine_load_monitor: heartbeat failed")


async def routine_load_monitor_loop() -> None:
    """常驻循环：每 ROUTINE_LOAD_MONITOR_INTERVAL_SEC（默认 120s）跑一轮
    _routine_load_monitor_tick()。flag 关闭时立即返回（监控完全不运行）；
    flag 打开后才进入循环。外层 try/except 兜底，与 pg_sync_loop 同写法——
    单轮失败不该杀死整个后台任务，下一轮继续。"""
    from thor_platform.config import settings

    if not settings.ROUTINE_LOAD_MONITOR_ENABLED:
        return

    while True:
        try:
            await _routine_load_monitor_tick()
        except Exception:  # noqa: BLE001
            log.exception("routine_load_monitor loop tick failed")
        await asyncio.sleep(ROUTINE_LOAD_MONITOR_INTERVAL_SEC)


def register() -> None:
    """挂进调度注册器。由 app.scheduling.job_modules import 时调用一次
    ——与 pg_sync.register() 同约定。"""
    from thor.scheduling import registry

    registry.register(registry.Job(
        name="doris_routine_load_monitor",
        fn=routine_load_monitor_loop,
        kind="background"))


register()
