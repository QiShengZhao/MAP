"""端到端：commerce cart-recovery 剧本部署 v2 → 守护指标破线 → 真的回滚
到 v1（不只是版本号对，是触发行为真的变回去了）。

链路：``rsi_round.apply_round``（走 F-20 之前就有的 L-A 窄通路）产出带
回滚位的 ``ApplyResult`` → ``execution.guard_rollback_hook.
sample_evaluate_and_maybe_rollback``（采样 → 复用 F-23 的
``check_guard_metrics`` 判定/告警 → ``engine.rsi.rollback.
execute_rollback`` 真的切回）→ 用 ``pilot.run_cart_recovery_pilot`` 在
elevated 场景下验证「当前生效剧本」的触发行为回到了 v1。

行为级断言手法照抄 ``test_commerce_rsi_round.py::
test_tightened_playbook_actually_changes_behavior``：elevated 场景
（弃购率 0.32）卡在 v1(0.3 触发) / v2(0.35 不触发) 之间，用触发与否而不是
版本号来证明回滚真的生效。
"""
from unittest.mock import AsyncMock

from thor.engine.rsi.rollback import InMemoryActiveStateStore
from thor.execution.guard_rollback_hook import sample_evaluate_and_maybe_rollback
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.pilot import run_cart_recovery_pilot
from integration.commerce.packs.rsi_round import apply_round, run_first_rsi_round
from integration.commerce.packs.sim import CartRecoverySim


async def _deploy_v2():
    """跑一轮逆风试点 → 生成收紧提案 → apply 成 v2，带回滚位（老三样，
    与 test_commerce_rsi_round.py 的部署步骤完全一致）。"""
    round_report = await run_first_rsi_round(episodes=24, recovery_factor=0.0)
    result = await apply_round(round_report)
    assert result is not None and result.applied
    assert result.new_playbook.version == 2
    assert result.old_playbook.version == 1
    return result


async def _elevated_triggered(playbook) -> bool:
    sim = CartRecoverySim()
    sim.reset("elevated", 3)
    report = await run_cart_recovery_pilot(sim, playbook=playbook)
    return report.triggered


def _degraded_metric_source():
    """劣化的转化率：0.20 -> 0.05，跌幅 0.15 远超 default_guard_metrics()
    的 0.02 容忍度；refund_rate 持平，只让一条信号破线，验证「一条就够」。
    默认守护指标集合（``guard_metrics_hook.default_guard_metrics()``）同时
    声明了 conversion_rate/refund_rate，两个信号都要给全，否则会被
    「缺数据 fail loud」拦下——这里刻意给全，缺数据场景由专门的测试覆盖。
    """
    async def _source():
        return ({"conversion_rate": 0.20, "refund_rate": 0.05},
                {"conversion_rate": 0.05, "refund_rate": 0.05})
    return _source


def _healthy_metric_source():
    async def _source():
        return ({"conversion_rate": 0.20, "refund_rate": 0.05},
                {"conversion_rate": 0.205, "refund_rate": 0.05})
    return _source


async def test_degraded_guard_metric_rolls_back_playbook_behavior_to_v1(
        monkeypatch):
    result = await _deploy_v2()
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, result.new_playbook)  # 部署落地：v2 生效

    # 部署后：elevated 场景不再触发（v2 阈值 0.35 > 0.32）
    assert not await _elevated_triggered(store.get_active("sim", cr.PLAYBOOK_ID))

    publish = AsyncMock(return_value=None)
    from thor.execution import guard_metrics_hook as hook
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    verdict, record = await sample_evaluate_and_maybe_rollback(
        metric_source=_degraded_metric_source(), apply_result=result,
        store=store, target_id=cr.PLAYBOOK_ID, env="sim")

    assert verdict.must_roll_back
    assert record is not None and record.already_applied is False
    assert record.level == "L-A"
    breach_signals = [b.signal for b in record.breaches]
    assert "conversion_rate" in breach_signals
    publish.assert_awaited_once()             # F-23 告警通道仍然触发

    # 核心断言：真的切回了 v1 的*行为*，不是只对了版本号
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.version == 1                # 弱断言：版本号
    assert await _elevated_triggered(active)   # 强断言：elevated 场景重新触发

    sim_direct = CartRecoverySim()
    sim_direct.reset("elevated", 3)
    reverted_report = await run_cart_recovery_pilot(sim_direct, playbook=active)
    assert reverted_report.triggered
    assert reverted_report.verdict in ("hit", "miss")   # 真的决策过，不是短路


async def test_healthy_guard_metric_does_not_roll_back(monkeypatch):
    result = await _deploy_v2()
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, result.new_playbook)

    publish = AsyncMock(return_value=None)
    from thor.execution import guard_metrics_hook as hook
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    verdict, record = await sample_evaluate_and_maybe_rollback(
        metric_source=_healthy_metric_source(), apply_result=result,
        store=store, target_id=cr.PLAYBOOK_ID, env="sim")

    assert not verdict.must_roll_back
    assert record is None
    publish.assert_not_called()

    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.version == 2                  # 仍是 v2，没被动过
    assert not await _elevated_triggered(active)  # v2 的行为原样保留


async def test_missing_guard_metric_data_fails_loud_and_does_not_roll_back(
        monkeypatch):
    """缺数据必须响，不能被静默当成「没劣化」放过——若这里吞掉异常，
    一次真正的指标缺失就会被当成健康部署，比没有守护指标更危险。"""
    result = await _deploy_v2()
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, result.new_playbook)

    publish = AsyncMock(return_value=None)
    from thor.execution import guard_metrics_hook as hook
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    async def _missing_current():
        return ({"conversion_rate": 0.20}, {})   # current 缺信号

    from thor.engine.contracts import ContractError
    import pytest
    with pytest.raises(ContractError):
        await sample_evaluate_and_maybe_rollback(
            metric_source=_missing_current, apply_result=result,
            store=store, target_id=cr.PLAYBOOK_ID, env="sim")

    publish.assert_not_called()
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.version == 2                  # 状态原封不动，没有被误回滚


async def test_repeated_trigger_of_same_rollback_is_idempotent(monkeypatch):
    result = await _deploy_v2()
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, result.new_playbook)

    publish = AsyncMock(return_value=None)
    from thor.execution import guard_metrics_hook as hook
    monkeypatch.setattr(hook.redis_client, "publish", publish)

    verdict1, record1 = await sample_evaluate_and_maybe_rollback(
        metric_source=_degraded_metric_source(), apply_result=result,
        store=store, target_id=cr.PLAYBOOK_ID, env="sim")
    active_after_first = store.get_active("sim", cr.PLAYBOOK_ID)

    # 同一破线判定第二次触发（比如调度器重试/告警通道被消费两次）
    verdict2, record2 = await sample_evaluate_and_maybe_rollback(
        metric_source=_degraded_metric_source(), apply_result=result,
        store=store, target_id=cr.PLAYBOOK_ID, env="sim")
    active_after_second = store.get_active("sim", cr.PLAYBOOK_ID)

    assert record1.already_applied is False
    assert record2.already_applied is True       # 第二次是幂等短路
    assert active_after_first.version == active_after_second.version == 1
    assert active_after_first is active_after_second  # 没有二次写入替换对象
