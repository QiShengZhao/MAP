"""三期批次 3A0-8b：GuardTarget 持久化 + apply 接线。

覆盖任务书 §6 的六项：

1. 注册（直接落库）→ 定时器下一轮加载 → 评估（健康路径，行留 active）。
2. 过期不加载（且被顺带扫成 ``status=expired``）。
3. 回滚后状态流转（``status`` 从 ``active`` 变 ``rolled_back``）。
4. 反序列化坏行告警（``kind=deserialize_error``）、不崩溃、不误回滚。
5. apply 成功自动落 target 的端到端（L-A：``rsi_round.apply_round``）。
6. ``settler.py`` 读 ``exogenous_shocks`` 表判 confounded。

不重复测 ``evaluate_guard_metrics``/``check_guard_metrics``/
``execute_rollback``/结算器 verdict 判定规则本身的逻辑——那些分别在
``test_engine_rsi_guard_metrics.py``/``test_guard_metrics_hook.py``/
``test_engine_rsi_rollback.py``/``test_outcome_settler.py`` 里覆盖过了，
本文件只测"持久化落地之后，定时器/结算器怎么从表里把它们捡回来评估"。
"""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

# 注册 ERP 表到 Base.metadata（conftest 的 create_all 才能建出 erp_* 表，
# decision.settled 落进 erp_outbox_events——与 test_outcome_settler.py
# 同一先例）。
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.domain import guard_models
from thor.domain.models import AgentDecision, DecisionOutcome
from thor.engine.rsi.apply import ApplyResult
from thor_platform.redis_client import redis_client as real_redis_client
from MAPstore.packs.commerce import cart_recovery as cr
from MAPstore.packs.commerce.rsi_round import apply_round, run_first_rsi_round
from thor.scheduling import guard_metrics_job as job

PLAYBOOK_V1 = cr.build_playbook(version=1)
PLAYBOOK_V2 = cr.build_playbook(threshold=0.35, version=2)


def _apply_result_v2() -> ApplyResult:
    return ApplyResult(applied=True, reason="applied", old_playbook=PLAYBOOK_V1,
                       new_playbook=PLAYBOOK_V2, eval_report=None)


def _fixed_metric_source_factory(row):
    """测试专用 metric_source_kind：baseline/current 直接从
    ``metric_source_config_json`` 读，绕开真实信号源，保证可控确定性
    （与 ``test_guard_metrics_timer.py`` 的 ``_degraded_source``/
    ``_healthy_source`` 同一诉求，只是这里要经过一次真实的 DB 反序列化
    往返）。"""
    cfg = row.metric_source_config_json or {}
    baseline = dict(cfg.get("baseline") or {})
    current = dict(cfg.get("current") or {})

    async def _source():
        return baseline, current
    return _source


job.register_metric_source_kind("test.fixed", _fixed_metric_source_factory)


# ---------------------------------------------------------------- fixtures

@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 db_mod.SessionLocal 指到测试引擎——session_for(CATALOG)/
    session_for(PLATFORM) 在测试环境下都回落到同一个 sqlite 引擎（与
    ``test_outcome_settler.py``/既有 ``client`` fixture 的套路一致）。
    """
    from thor_platform import db as db_mod
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    return factory


@pytest.fixture(autouse=True)
def _redis_patches(monkeypatch):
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


async def _register_target_row(
        db_factory, *, env="sim", target_id=None, apply_result=None,
        expires_at=None, metric_source_kind="test.fixed",
        metric_source_config=None, tenant_id=""):
    target_id = target_id or cr.PLAYBOOK_ID
    apply_result = apply_result or _apply_result_v2()
    expires_at = expires_at or (datetime.utcnow() + timedelta(days=1))
    async with db_factory() as s:
        await guard_models.record_guard_target(
            s, env=env, tenant_id=tenant_id, target_id=target_id,
            apply_result=apply_result, metrics=None,
            metric_source_kind=metric_source_kind,
            metric_source_config=metric_source_config or {}, baseline={},
            expires_at=expires_at)
        await s.commit()


async def _load_row(db_factory, target_id):
    async with db_factory() as s:
        return await s.scalar(select(guard_models.GuardTargetRecord).where(
            guard_models.GuardTargetRecord.target_id == target_id))


_HEALTHY_CFG = {"baseline": {"conversion_rate": 0.20, "refund_rate": 0.05},
                "current": {"conversion_rate": 0.205, "refund_rate": 0.05}}
_DEGRADED_CFG = {"baseline": {"conversion_rate": 0.20, "refund_rate": 0.05},
                 "current": {"conversion_rate": 0.05, "refund_rate": 0.05}}


# ------------------------------------------------- 1. 注册 → 加载 → 评估

async def test_registered_target_is_loaded_and_evaluated_by_timer(db):
    await _register_target_row(db, metric_source_config=_HEALTHY_CFG)

    checked = await job.run_guard_metrics_tick()

    assert checked == 1
    row = await _load_row(db, cr.PLAYBOOK_ID)
    assert row.status == guard_models.STATUS_ACTIVE


async def test_healthy_target_does_not_alert(db, _redis_patches):
    await _register_target_row(db, metric_source_config=_HEALTHY_CFG)

    await job.run_guard_metrics_tick()

    _redis_patches.assert_not_called()


# ------------------------------------------------------- 2. 过期不加载

async def test_expired_target_is_not_evaluated_and_marked_expired(db):
    past = datetime.utcnow() - timedelta(hours=1)
    await _register_target_row(
        db, expires_at=past, metric_source_config=_HEALTHY_CFG)

    checked = await job.run_guard_metrics_tick()

    assert checked == 0
    row = await _load_row(db, cr.PLAYBOOK_ID)
    assert row.status == guard_models.STATUS_EXPIRED


# --------------------------------------------------- 3. 回滚后状态流转

async def test_breach_marks_persisted_row_rolled_back(db, _redis_patches):
    await _register_target_row(db, metric_source_config=_DEGRADED_CFG)

    checked = await job.run_guard_metrics_tick()

    assert checked == 1
    _redis_patches.assert_awaited_once()
    row = await _load_row(db, cr.PLAYBOOK_ID)
    assert row.status == guard_models.STATUS_ROLLED_BACK


async def test_rolled_back_row_is_not_reevaluated_next_tick(db, _redis_patches):
    await _register_target_row(db, metric_source_config=_DEGRADED_CFG)
    await job.run_guard_metrics_tick()
    _redis_patches.reset_mock()

    checked_again = await job.run_guard_metrics_tick()

    assert checked_again == 0                   # status != active，不再加载
    _redis_patches.assert_not_called()


# ----------------------------------------------- 4. 反序列化坏行 → 告警

async def test_deserialize_failure_alerts_and_does_not_crash_or_rollback(
        db, _redis_patches):
    async with db() as s:
        s.add(guard_models.GuardTargetRecord(
            env="sim", tenant_id="", target_id="broken.target", level="L-A",
            apply_result_json={"old_playbook": {"id": "bad"}},  # 缺必需字段
            metrics_json=None, metric_source_kind="test.fixed",
            metric_source_config_json={"baseline": {}, "current": {}},
            baseline_json={}, status=guard_models.STATUS_ACTIVE,
            registered_at=datetime.utcnow(),
            expires_at=datetime.utcnow() + timedelta(days=1)))
        await s.commit()

    checked = await job.run_guard_metrics_tick()

    assert checked == 0                          # 坏行不计入本轮评估集
    _redis_patches.assert_awaited_once()
    channel, payload = _redis_patches.await_args.args
    assert channel == "engine:guard_metrics:alerts"
    assert "deserialize_error" in payload

    row = await _load_row(db, "broken.target")
    assert row.status == guard_models.STATUS_ACTIVE   # 不崩溃、不误回滚


async def test_unknown_metric_source_kind_alerts_as_deserialize_error(
        db, _redis_patches):
    """反序列化本身可以成功，但 metric_source_kind 没有注册工厂——同样
    是"这一轮看不懂"，走同一条告警通道，不崩溃。"""
    await _register_target_row(
        db, target_id="orphan.target", metric_source_kind="nobody.registered.this")

    checked = await job.run_guard_metrics_tick()

    assert checked == 0
    _redis_patches.assert_awaited_once()
    _, payload = _redis_patches.await_args.args
    assert "deserialize_error" in payload
    row = await _load_row(db, "orphan.target")
    assert row.status == guard_models.STATUS_ACTIVE


# --------------------------------------------- 5. apply 成功端到端（L-A）

async def test_apply_round_registers_guard_target_end_to_end(db, _redis_patches):
    round_report = await run_first_rsi_round(episodes=24, recovery_factor=0.0)
    result = await apply_round(round_report)
    assert result is not None and result.applied

    row = await _load_row(db, result.new_playbook.id)
    assert row is not None
    assert row.env == "sim"
    assert row.status == guard_models.STATUS_ACTIVE
    assert row.level == "L-A"
    assert row.metric_source_kind == "commerce.event_signal_feed"
    # 回滚位（旧版剧本）真实可反序列化，version 与实际一致
    rebuilt = guard_models.deserialize_apply_result(
        row.level, row.apply_result_json)
    assert rebuilt.applied is True
    assert rebuilt.old_playbook.version == 1

    checked = await job.run_guard_metrics_tick()
    assert checked >= 1                          # 定时器真的从表里捡到了它


# ------------------------------------------- 6. settler 读表判 confounded

async def test_settler_reads_exogenous_shock_table_and_marks_confounded(db):
    from thor.intelligence.outcome.settler import OutcomeSettler

    acted = datetime.utcnow() - timedelta(days=1)
    async with db() as s:
        decision = AgentDecision(
            tenant_id="t1", env="prod", domain="commerce",
            agent_type="pricing_agent", source="playbook",
            playbook_id="commerce.reprice.v1", playbook_version=1,
            attribution_method="holdout", hypothesis="test hypothesis",
            action="commerce.pricing.adjust",
            expected_signal="commerce.test.signal", expected_direction="up",
            expected_min_delta=100.0, activation_lag_sec=0,
            observation_window_sec=0, status="executed",
            snapshot_json={"signals": {"commerce.test.signal": 1000.0}},
            acted_at=acted)
        s.add(decision)
        await s.commit()
        decision_id = decision.id

        s.add(guard_models.ExogenousShockRecord(
            tenant_id="", env="prod", domain="commerce",
            reason="warehouse_outage_2026_08_17",
            starts_at=acted - timedelta(hours=1),
            ends_at=datetime.utcnow() + timedelta(hours=1)))
        await s.commit()

    class _MustNotBeCalledResolver:
        domain = "commerce"

        async def observe(self, decision, *, now):
            raise AssertionError(
                "confounded (exogenous shock) must short-circuit before "
                "the resolver is ever called")

    settler = OutcomeSettler(resolvers={"commerce": _MustNotBeCalledResolver()})
    result = await settler.run_once()

    assert len(result.settled) == 1
    assert result.settled[0].verdict == "confounded"

    async with db() as s:
        outcome = await s.scalar(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == decision_id))
    assert outcome is not None
    assert outcome.confounded_reason == "warehouse_outage_2026_08_17"
    assert outcome.feeds_rsi is False
