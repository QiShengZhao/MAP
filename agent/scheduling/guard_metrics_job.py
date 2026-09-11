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
from datetime import datetime
from typing import Callable

from map_platform.config import settings
from agent.domain import guard_models
from agent.engine.contracts import ContractError
from agent.engine.rsi.guard_metrics import GuardMetric
from agent.engine.rsi.rollback import (ActiveStateStore, AnyApplyResult,
                                     InMemoryActiveStateStore)
from agent.execution.guard_metrics_hook import GUARD_METRIC_ALERT_CHANNEL
from agent.execution.guard_rollback_hook import (MetricSource,
                                               sample_evaluate_and_maybe_rollback)
from map_platform import db as db_mod
from map_platform.db_bindings import PLATFORM
from map_platform.redis_client import redis_client
from agent.scheduling import registry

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


# ------------------------------------------- metric_source_kind 分发（3A0-8b）
#
# 持久化的 GuardTarget（见 ``app.domain.guard_models.GuardTargetRecord``）
# 只存 ``metric_source_kind``（字符串标签）+ ``metric_source_config_json``
# （重建参数）——``MetricSource`` 本身是个 async 可调用对象，序列化不了。
# domain pack 在自己的 apply round 文件里（通常在模块 import 时）调用
# ``register_metric_source_kind`` 声明「这个 kind 该怎么重建成一个真的
# 会取值的 MetricSource」，与
# ``agent.intelligence.outcome.resolvers.default_resolvers()`` 的域注册表
# 同一精神。
_metric_source_factories: dict[
    str, Callable[["guard_models.GuardTargetRecord"], MetricSource]] = {}


def register_metric_source_kind(kind: str, factory) -> None:
    """重复注册同一 kind 直接覆盖——模块重复 import 是 Python 正常行为，
    与 ``register_guard_target`` 对同一 ``(env, target_id)`` 的覆盖语义
    一致，不是配置错误（``registry.register`` 对重名 job 的 fail-loud
    不适用于这里：那边"重名"意味着两个不同的东西争一个名字，这里"重复
    注册"通常是同一个 domain pack 模块被多次 import 触发的同一份声明）。
    """
    _metric_source_factories[kind] = factory


def _build_metric_source(row: "guard_models.GuardTargetRecord") -> MetricSource:
    factory = _metric_source_factories.get(row.metric_source_kind)
    if factory is None:
        raise ContractError(
            f"no metric source factory registered for kind "
            f"{row.metric_source_kind!r} (env={row.env!r} "
            f"target={row.target_id!r}) — the domain pack that registered "
            "this guard target must be imported in this process before "
            "the timer can evaluate it")
    return factory(row)


def _target_from_row(row: "guard_models.GuardTargetRecord") -> GuardTarget:
    """反序列化一行持久化记录成一个可评估的 ``GuardTarget``。

    ``store`` 每次都给一个全新的 ``InMemoryActiveStateStore()``（不是跨
    tick 复用的单例）——这不是偷懒：一旦 ``execute_rollback`` 真的触发，
    本模块立刻把这一行的 ``status`` 翻成 ``rolled_back``（见
    ``_mark_rolled_back_best_effort``），下一轮它就不会再被加载/重建，
    ``store`` 里写入的值也就不需要跨 tick 存活；store 只在"健康 target
    连续多轮被评估、从未触发回滚"的路径上完全用不到（``execute_rollback``
    压根不会被调用），以及"这一轮刚好触发回滚"的路径上只用一次（幂等
    判断的对象是本次评估内部的 before/after，不依赖上一轮遗留的状态）。
    """
    apply_result = guard_models.deserialize_apply_result(
        row.level, row.apply_result_json)
    metrics = guard_models.deserialize_guard_metrics(row.metrics_json)
    metric_source = _build_metric_source(row)
    return GuardTarget(
        env=row.env, target_id=row.target_id, apply_result=apply_result,
        store=InMemoryActiveStateStore(), metric_source=metric_source,
        metrics=metrics)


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


async def _alert_deserialize_error(env: str, target_id: str,
                                   exc: Exception) -> None:
    """一行持久化的 guard target 反序列化失败（JSON 损坏/缺字段/
    ``metric_source_kind`` 未注册工厂等）：告警一次（去重，复用
    ``_alert_missing_data`` 同一去重通道与频道），不崩溃、不回滚——这条
    行既没有被判定为劣化也没有被判定为健康，只是"这一轮看不懂"，与缺
    数据是同一类"评估不了"而非"评估出结论"的状况（``kind`` 字段用
    ``deserialize_error`` 与 ``missing_data``/劣化告警区分）。
    """
    key = f"guard_metrics:deserialize_error_alerted:{env}:{target_id}"
    acquired = await redis_client.set(
        key, "1", nx=True, ex=_MISSING_DATA_DEDUP_TTL_SEC)
    if not acquired:
        return
    payload = {"env": env, "target_id": target_id,
              "kind": "deserialize_error", "error": str(exc)}
    log.warning("GUARD TARGET DESERIALIZE ERROR env=%s target=%s error=%s",
               env, target_id, exc)
    await redis_client.publish(GUARD_METRIC_ALERT_CHANNEL,
                               json.dumps(payload, ensure_ascii=False))


async def _load_persisted_targets(now: datetime) -> tuple[GuardTarget, ...]:
    """从 ``guard_targets`` 表加载 active 且未过期的 target（3A0-8b 的
    真正接线——这是"定时器每轮实际评估数不再恒为 0"的地方）。单行反
    序列化失败不影响其它行（见 ``_alert_deserialize_error``）。

    DB 层整体不可用（表未迁移/连接失败）时整批降级为空元组，只记警告：
    生产环境里迁移已经跑过，这条分支基本只在"本进程从未配置过真实数据
    库"的单元测试里触发（比如只用内存注册通道的既有测试），让这批测试
    继续只评估内存注册的 target，而不是让整个定时循环因为一次探测性的
    DB 调用而报错——与 ``run_guard_metrics_tick`` 对单个 target 失败的
    容错哲学一致，只是把容错粒度上移到了"整批持久化 target 都取不到"
    这一层。
    """
    try:
        async with db_mod.session_for(PLATFORM) as db:
            rows = await guard_models.load_and_sweep_active_guard_targets(
                db, now=now)
            # 无条件 commit——``rows`` 只是"未过期"的子集，就算它是空的，
            # 过期扫描本身仍可能刚把若干行从 active 翻成 expired，那部分
            # 变更必须落库，不能因为"这轮没有可评估的 target"就被连带
            # 丢弃（``session_for`` 退出时不提交的事务会被隐式丢弃）。
            await db.commit()
            targets: list[GuardTarget] = []
            for row in rows:
                try:
                    targets.append(_target_from_row(row))
                except Exception as exc:  # noqa: BLE001
                    await _alert_deserialize_error(row.env, row.target_id, exc)
            return tuple(targets)
    except Exception:  # noqa: BLE001
        log.warning(
            "guard_targets table unavailable this tick — evaluating "
            "in-memory-registered targets only", exc_info=True)
        return ()


async def _mark_rolled_back_best_effort(env: str, target_id: str) -> None:
    """回滚发生后把持久化行标 ``status=rolled_back``——它不再需要被
    评估。best-effort：这里失败不能反过来否定已经真实发生的回滚（状态
    切回已经通过 ``execute_rollback`` 完成并已由调用方记入日志/告警），
    只是下一轮加载时这行可能被重复评估一次（幂等短路会接住，不会二次
    回滚，见 ``rollback.execute_rollback`` 的 ``already_applied`` 语义），
    不是数据损坏。
    """
    try:
        async with db_mod.session_for(PLATFORM) as db:
            await guard_models.mark_guard_target_rolled_back(
                db, env=env, target_id=target_id)
            await db.commit()
    except Exception:  # noqa: BLE001
        log.warning(
            "failed to persist rolled_back status for guard target env=%s "
            "target=%s (best effort — the rollback itself already "
            "succeeded)", env, target_id, exc_info=True)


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
        await _mark_rolled_back_best_effort(target.env, target.target_id)


async def run_guard_metrics_tick() -> int:
    """一次完整评估：对每个已注册（内存通道）+ 每个已持久化（``guard_
    targets`` 表，3A0-8b）的 target 各跑一次。flag 关闭时直接返回 0，
    **不消费任何 target、不碰 redis、不碰数据库**——「默认开是止血项」
    的另一半是「关掉就是真关掉」，不留一条旁路继续偷偷跑。

    内存注册表（``register_guard_target``）继续保留为测试注入通道；生产
    调用方（packs/commerce 各 round 文件）写的是 ``guard_targets`` 表，
    经 ``_load_persisted_targets`` 在这里被读回——两个来源在同一轮内合并
    评估，互不排斥。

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
    now = datetime.utcnow()
    targets = registered_guard_targets() + await _load_persisted_targets(now)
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
