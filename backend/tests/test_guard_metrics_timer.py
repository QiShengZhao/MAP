"""3A0-8：guard_metrics 定时消费器（二期结项结转-6）。

覆盖：

1. 注册器等价性——``scheduler.py`` 改造后，原有 7 个 tick job + 4 个后台
   job 全部仍被注册（tick 顺序不变、tick 阶段共享 try/except 语义不变），
   新增的 ``guard_metrics_timer`` 也在后台 job 之列。
2. 劣化（``must_roll_back``）→ 复用 F-24 ``execute_rollback`` 真的切回 +
   F-23 告警通道触发（不新增判定逻辑，只验证接线）。
3. 缺数据（``ContractError``）：定时器接住、告警一次（去重：同一
   target 连续两轮仍缺数据不重复告警）、不回滚。
4. flag 关闭 → 整轮不消费任何 target、不碰 redis。
5. 重入幂等：同一破线 target 连续两轮评估，第二轮命中
   ``execute_rollback`` 的幂等短路，状态不会被"二次回滚"覆盖。

不重复测 ``evaluate_guard_metrics``/``check_guard_metrics``/
``execute_rollback`` 自身的判定逻辑——那些分别在
``test_engine_rsi_guard_metrics.py``/``test_guard_metrics_hook.py``/
``test_engine_rsi_rollback.py`` 里覆盖过了，本文件只测"定时器怎么调用
它们、多了什么"。
"""
from unittest.mock import AsyncMock

import pytest

from thor.engine.rsi.apply import ApplyResult
from thor.engine.rsi.rollback import InMemoryActiveStateStore
from thor_platform.redis_client import redis_client as real_redis_client
from thor.packs.commerce import cart_recovery as cr
from thor.scheduling import guard_metrics_job as job
from thor.scheduling import registry
from thor.scheduling import scheduler  # noqa: F401 — import 触发既有 job 注册

PLAYBOOK_V1 = cr.build_playbook(version=1)
PLAYBOOK_V2 = cr.build_playbook(threshold=0.35, version=2)


def _apply_result_v2() -> ApplyResult:
    return ApplyResult(applied=True, reason="applied", old_playbook=PLAYBOOK_V1,
                       new_playbook=PLAYBOOK_V2, eval_report=None)


def _degraded_source():
    async def _source():
        return ({"conversion_rate": 0.20, "refund_rate": 0.05},
                {"conversion_rate": 0.05, "refund_rate": 0.05})
    return _source


def _healthy_source():
    async def _source():
        return ({"conversion_rate": 0.20, "refund_rate": 0.05},
                {"conversion_rate": 0.205, "refund_rate": 0.05})
    return _source


def _missing_source():
    async def _source():
        return ({"conversion_rate": 0.20}, {})  # current 缺信号
    return _source


@pytest.fixture(autouse=True)
def _redis_patches(monkeypatch):
    """``guard_metrics_job``/``guard_metrics_hook`` 都直接 import 同一个
    ``redis_client`` 单例——patch 这个对象本身的方法（而不是替换模块级
    名字绑定），两边的调用自然都打到同一份 fake 上，与
    ``test_guard_metrics_hook.py``/``test_commerce_guard_rollback_e2e.py``
    的既有 patch 方式一致。
    """
    publish = AsyncMock(return_value=None)
    monkeypatch.setattr(real_redis_client, "publish", publish)

    dedup_keys: set[str] = set()

    async def _fake_set(key, value, nx=False, ex=None):
        if nx and key in dedup_keys:
            return None
        dedup_keys.add(key)
        return True

    monkeypatch.setattr(real_redis_client, "set", _fake_set)
    return publish


@pytest.fixture(autouse=True)
def _clear_guard_targets():
    job._reset_for_tests()
    yield
    job._reset_for_tests()


@pytest.fixture
def _isolated_job_registry():
    """注册器机制本身的测试需要往里塞假 job / 触发重名冲突——不能直接
    操作生产注册表（会把 scheduler.py 的真实 job 挤掉，殃及其它测试文件）。
    进入前快照、退出后原样恢复。
    """
    snapshot = dict(registry._jobs)
    registry._reset_for_tests()
    yield registry
    registry._reset_for_tests()
    registry._jobs.update(snapshot)


# ------------------------------------------------------- 1. 注册器等价性 --


def test_original_tick_jobs_registered_in_original_order():
    assert registry.tick_job_names() == (
        # These data-plane jobs are imported by job_modules before the
        # historical scheduler jobs, so their registration order is part of
        # the registry contract.
        "data_quality_tick", "report_subscription_tick",
        "dispatch_execution_outbox",
        "recover_stuck_runs", "expire_stale_approvals",
        "beat_scheduler", "recover_unqueued_runs",
        "cancel_unpaid_shop_orders", "scan_support_sla_breaches",
        "run_shop_ops_automations")


def test_original_background_jobs_plus_guard_metrics_timer_registered():
    bg = set(registry.background_job_names())
    assert bg == {"resume_scanner_loop", "stale_paused_scanner_loop",
                 # Trajectory archival is Agent-owned and is started by
                 # agent.main; registering it here would run a duplicate in
                 # the platform scheduler process.
                 "guard_metrics_timer",
                 "outcome_settler_timer",
                 # 3B2-1：Eval-prod 背离监控周报定时任务，见
                 # agent.intelligence.eval_registry.divergence_job。
                 "eval_divergence_report_timer",
                 # 3B6-1：90 天 sim 定期回归（3B 会话注册）。
                 "sim_regression_timer",
                 # 3A2-3：PG→Doris 批同步（见 analytics.ingest.pg_sync）。
                 # 预先存在的登记缺口（job_modules.py 在 b52d819 已经 import
                 # 了 pg_sync，但这份清单断言当时没同步更新）——本次顺手补
                 # 上，不是本任务新增的 job。
                 "analytics_pg_sync",
                 # 3A3-3：事件归档 job（run-events + domain-events →
                 # map-raw/events/，见 app.eventbus.event_archiver）。
                 "event_archiver_timer",
                 # 3A2-6：domain-events Avro→JSON 桥接常驻模式（见
                 # analytics.ingest.domain_events_bridge）。
                 "domain_events_bridge_timer",
                 # 3A6-2：PG 明细表清理任务（ADR-21，见
                 # agent.intelligence.governance.retention）。flag 默认关。
                 "retention_sweeper_timer",
                 # 3A6-2 收尾项：Doris routine load 存活监控。
                 "doris_routine_load_monitor"}


def test_register_rejects_duplicate_job_name(_isolated_job_registry):
    reg = _isolated_job_registry

    async def _noop() -> None:
        return None

    reg.register(reg.Job("dup", _noop, kind="tick"))
    with pytest.raises(ValueError, match="already registered"):
        reg.register(reg.Job("dup", _noop, kind="background"))


async def test_run_tick_jobs_preserves_order_and_stops_on_exception(
        _isolated_job_registry):
    """迁移前 main() 是硬编码顺序 await，一个失败后面的都不跑（外层单个
    try/except 兜住整轮）。迁移后必须是同一语义，不是"各自独立 try/except
    继续跑下一个"。"""
    reg = _isolated_job_registry
    calls: list[str] = []

    async def _ok_a() -> None:
        calls.append("a")

    async def _boom() -> None:
        calls.append("boom")
        raise RuntimeError("kaboom")

    async def _ok_c() -> None:
        calls.append("c")

    reg.register(reg.Job("a", _ok_a, kind="tick"))
    reg.register(reg.Job("b", _boom, kind="tick"))
    reg.register(reg.Job("c", _ok_c, kind="tick"))

    with pytest.raises(RuntimeError, match="kaboom"):
        await reg.run_tick_jobs()

    assert calls == ["a", "boom"]  # c 没跑


async def test_start_background_jobs_launches_each_registered_job(
        _isolated_job_registry):
    import asyncio
    reg = _isolated_job_registry
    started: list[str] = []

    async def _bg() -> None:
        started.append("bg")

    reg.register(reg.Job("bg-job", _bg, kind="background"))
    reg.start_background_jobs()
    await asyncio.sleep(0)

    assert started == ["bg"]


# --------------------------------------------------- 2. 劣化 → 回滚+告警 --


async def test_breach_rolls_back_via_f24_and_alerts_via_f23(_redis_patches):
    publish = _redis_patches
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    job.register_guard_target(job.GuardTarget(
        env="sim", target_id=cr.PLAYBOOK_ID, apply_result=_apply_result_v2(),
        store=store, metric_source=_degraded_source()))

    checked = await job.run_guard_metrics_tick()

    assert checked == 1
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.version == 1                      # 真的回滚到 v1
    publish.assert_awaited_once()
    channel, payload = publish.await_args.args
    assert channel == "engine:guard_metrics:alerts"
    assert "conversion_rate" in payload


async def test_healthy_target_does_not_roll_back_or_alert(_redis_patches):
    publish = _redis_patches
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    job.register_guard_target(job.GuardTarget(
        env="sim", target_id=cr.PLAYBOOK_ID, apply_result=_apply_result_v2(),
        store=store, metric_source=_healthy_source()))

    await job.run_guard_metrics_tick()

    assert store.get_active("sim", cr.PLAYBOOK_ID).version == 2  # 未被动过
    publish.assert_not_called()


# --------------------------------------------- 3. 缺数据 → 告警不回滚 ----


async def test_missing_data_is_caught_alerted_once_and_not_rolled_back(
        _redis_patches):
    publish = _redis_patches
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    job.register_guard_target(job.GuardTarget(
        env="sim", target_id=cr.PLAYBOOK_ID, apply_result=_apply_result_v2(),
        store=store, metric_source=_missing_source()))

    # 两轮：ContractError 每轮都会抛，但告警要去重
    checked1 = await job.run_guard_metrics_tick()
    checked2 = await job.run_guard_metrics_tick()

    assert checked1 == checked2 == 1
    assert store.get_active("sim", cr.PLAYBOOK_ID).version == 2  # 没被误回滚
    publish.assert_awaited_once()                                # 去重生效
    channel, payload = publish.await_args.args
    assert channel == "engine:guard_metrics:alerts"
    assert "missing_data" in payload


# ------------------------------------------------------- 4. flag 关 → 不跑 -


async def test_flag_disabled_skips_tick_entirely(monkeypatch, _redis_patches):
    publish = _redis_patches
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "GUARD_METRICS_TIMER_ENABLED", False)
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    job.register_guard_target(job.GuardTarget(
        env="sim", target_id=cr.PLAYBOOK_ID, apply_result=_apply_result_v2(),
        store=store, metric_source=_degraded_source()))

    checked = await job.run_guard_metrics_tick()

    assert checked == 0
    publish.assert_not_called()
    assert store.get_active("sim", cr.PLAYBOOK_ID).version == 2


# --------------------------------------------------------- 5. 重入幂等 ----


async def test_repeated_tick_after_rollback_is_idempotent(_redis_patches):
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    job.register_guard_target(job.GuardTarget(
        env="sim", target_id=cr.PLAYBOOK_ID, apply_result=_apply_result_v2(),
        store=store, metric_source=_degraded_source()))

    await job.run_guard_metrics_tick()
    active_after_first = store.get_active("sim", cr.PLAYBOOK_ID)
    await job.run_guard_metrics_tick()
    active_after_second = store.get_active("sim", cr.PLAYBOOK_ID)

    assert active_after_first.version == active_after_second.version == 1
    assert active_after_first is active_after_second  # 没有二次写入替换对象
