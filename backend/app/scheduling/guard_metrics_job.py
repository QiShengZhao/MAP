"""guard_metrics 定时消费器（3A0-8，二期结项结转-6：F-23/F-24 上线后
guard_metrics 只有手动触发点，prod 旗标已全开，守护指标裸奔）。

链路复用，不重造：

    GuardTarget（本模块新增：一次「已部署对象」该怎么盯防的登记）
      -> guard_rollback_hook.sample_evaluate_and_maybe_rollback（F-23+F-24
         已有的「采样 -> 判定+告警 -> 必要时回滚」编排，逐字节复用）
      -> 劣化：check_guard_metrics 内部已经发一次 F-23 告警
         （``engine:guard_metrics:alerts`` 频道）+ execute_rollback 真的
         切回（F-24）——这条路径本模块不新增任何逻辑，只负责按周期触发它。

本模块真正新增的只有两件事：

1. **一个可被外部注册的「已部署对象」清单**（``GuardTarget`` +
   ``register_guard_target``/``registered_guard_targets``）。
   ``check_guard_metrics``/``execute_rollback`` 都是纯粹的「给什么就判什么」
   ——没人告诉定时器"现在都有哪些对象处于已部署状态、该用哪个
   ``ApplyResult`` 做回滚位、指标去哪采"，定时器就无事可评。真正在每次
   自改进部署后把这些信息喂进来是 E 线（``packs/`` 独占，见
   parallel-plan §3-5）的事，本任务边界不许碰 ``packs/``——这里只建好
   注册入口，**当前没有任何生产调用方调用它**，是本任务交付时的已知
   缺口，不是假装接完整了，见任务报告。
2. **缺数据（``ContractError``）与判定劣化是两回事**：
   ``evaluate_guard_metrics``/``check_guard_metrics`` 对缺数据的处理是
   「fail loud，异常直接冒泡」——这在一次性手动调用里是对的（人看得见
   traceback），但定时器如果不接住，一次缺数据会打断整轮循环、把同一轮
   里排在后面的其他 target 一并跳过，而且异常会被 ``guard_metrics_loop``
   外层 ``log.exception`` 吞掉后**沉默等下一轮**——没人会主动去翻日志。
   本模块在每个 target 级别单独接住 ``ContractError``，告警一次（去重，
   见 ``_alert_missing_data``），不回滚，然后继续下一个 target。
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

from app.config import settings
from app.engine.contracts import ContractError
from app.engine.rsi.guard_metrics import GuardMetric
from app.engine.rsi.rollback import ActiveStateStore, AnyApplyResult
from app.execution.guard_metrics_hook import GUARD_METRIC_ALERT_CHANNEL
from app.execution.guard_rollback_hook import (MetricSource,
                                               sample_evaluate_and_maybe_rollback)
from app.infra.redis_client import redis_client
from app.scheduling import registry

log = logging.getLogger("guard-metrics-timer")

# 缺数据告警去重窗口——量级与 burn_monitor.DEDUP_TTL（1800s）一致：同一
# (env, target_id) 在窗口内重复缺数据只报一次，避免每 5 分钟刷一条同样的
# 告警。窗口到期后如果仍然缺数据，会再报一次——这不是「压死不再提」，
# 是「别刷屏」，与 burn_monitor 对同一 tenant 同一 level 的去重是同一诉求。
_MISSING_DATA_DEDUP_TTL_SEC = 1800


@dataclass(frozen=True)
class GuardTarget:
    """一个「已部署对象」：定时器每轮都要评估它的守护指标。

    字段与 ``sample_evaluate_and_maybe_rollback`` 的入参一一对应，注册时
    准备好、评估时原样透传，本模块不解释也不改写其中任何一个值的含义。
    ``metrics`` 为 ``None`` 时经 ``check_guard_metrics`` 落到
    ``default_guard_metrics()`` 兜底集合，同 F-23 语义。
    """

    env: str
    target_id: str
    apply_result: AnyApplyResult
    store: ActiveStateStore
    metric_source: MetricSource
    metrics: tuple[GuardMetric, ...] | None = None


# (env, target_id) -> GuardTarget。重复注册同一 (env, target_id) 视为
# 「这个对象又部署了一次新版本」，用新登记覆盖旧的——不是错误（与
# registry.register 对同名 job 的 fail-loud 不同语义：job 重名是配置
# 错误，target 重复登记是部署本身的正常演进）。
_targets: dict[tuple[str, str], GuardTarget] = {}


def register_guard_target(target: GuardTarget) -> None:
    _targets[(target.env, target.target_id)] = target


def unregister_guard_target(env: str, target_id: str) -> None:
    _targets.pop((env, target_id), None)


def registered_guard_targets() -> tuple[GuardTarget, ...]:
    return tuple(_targets.values())


def _reset_for_tests() -> None:
    _targets.clear()


async def _alert_missing_data(env: str, target_id: str, exc: Exception) -> None:
    """缺数据告警：一次去重窗口内只报一次（``set(..., nx=True, ex=...)``
    是原子判重——避免 get-then-setex 之间的竞态导致同一窗口内重复告警,
    这点比 ``burn_monitor.alert`` 的 get→setex 两步更严格一些）。复用
    F-23 已经建立的告警频道（``GUARD_METRIC_ALERT_CHANNEL``），payload 里
    用 ``kind=missing_data`` 与劣化告警（``kind`` 字段不存在，只有
    ``breaches``）区分，不新开一条通道。
    """
    key = f"guard_metrics:missing_data_alerted:{env}:{target_id}"
    acquired = await redis_client.set(
        key, "1", nx=True, ex=_MISSING_DATA_DEDUP_TTL_SEC)
    if not acquired:
        return
    payload = {"env": env, "target_id": target_id, "kind": "missing_data",
              "error": str(exc)}
    log.warning("GUARD METRIC MISSING DATA env=%s target=%s error=%s",
               env, target_id, exc)
    await redis_client.publish(GUARD_METRIC_ALERT_CHANNEL,
                               json.dumps(payload, ensure_ascii=False))


async def _evaluate_one(target: GuardTarget) -> None:
    try:
        verdict, record = await sample_evaluate_and_maybe_rollback(
            metric_source=target.metric_source,
            apply_result=target.apply_result, store=target.store,
            target_id=target.target_id, env=target.env,
            metrics=target.metrics)
    except ContractError as exc:
        # 缺数据 != 劣化：不回滚，只告警（去重）。不用 log.exception——
        # 这是预期会发生的运行时状况（信号源暂时取不到值），不是本模块
        # 的 bug，堆栈噪声没有价值，警示信息本身已经足够。
        await _alert_missing_data(target.env, target.target_id, exc)
        return
    if record is not None:
        log.warning(
            "guard metrics rollback executed target=%s env=%s level=%s "
            "already_applied=%s", target.target_id, target.env,
            record.level, record.already_applied)


async def run_guard_metrics_tick() -> int:
    """一次完整评估：对每个已注册的 target 各跑一次。flag 关闭时直接
    返回 0，**不消费任何 target、不碰 redis**——「默认开是止血项」的另一
    半是「关掉就是真关掉」，不留一条旁路继续偷偷跑。

    单个 target 评估失败（``ContractError`` 之外的异常，比如
    ``metric_source``/``store`` 自身抛的其它错误）不应该打断其余 target
    的评估——记日志继续，与 ``scheduler.py`` 里既有的
    ``poll_shop_tracking`` 对单个承运商失败的处理是同一哲学（局部失败不
    该扩散成全局失败）。

    返回值是本轮实际评估的 target 数，供调用方/测试观察，不是接口契约的
    一部分。
    """
    if not settings.GUARD_METRICS_TIMER_ENABLED:
        return 0
    targets = registered_guard_targets()
    for target in targets:
        try:
            await _evaluate_one(target)
        except Exception:
            log.exception("guard metrics tick failed for target env=%s "
                          "id=%s", target.env, target.target_id)
    return len(targets)


async def guard_metrics_loop() -> None:
    """常驻循环：``GUARD_METRICS_INTERVAL_SEC``（默认 300s）跑一轮
    ``run_guard_metrics_tick()``。外层 try/except 是双保险——
    ``run_guard_metrics_tick`` 内部已经把逐 target 的异常都接住了，这里
    再兜一层只是防「注册表本身损坏」之类不该发生的意外，与
    ``trajectory_archive_loop``/``stale_paused_scanner_loop`` 等既有
    *_loop 函数的写法一致，不是新花样。
    """
    interval = max(settings.GUARD_METRICS_INTERVAL_SEC, 1)
    while True:
        try:
            await run_guard_metrics_tick()
        except Exception:
            log.exception("guard metrics timer tick failed")
        await asyncio.sleep(interval)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次；不要在别处重复
    调用——``registry.register`` 对重名 job 是 fail loud，不是幂等覆盖。
    """
    registry.register(registry.Job(
        name="guard_metrics_timer", fn=guard_metrics_loop, kind="background"))


register()
