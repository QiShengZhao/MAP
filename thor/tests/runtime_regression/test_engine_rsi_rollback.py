"""engine/rsi/rollback.py：守护指标回滚执行器（判定 → 真的切回）。

F-23 的 ``guard_metrics_hook.check_guard_metrics`` 只评估 + 告警，刻意不
执行回滚。本文件测的是那道刻意留白之后的一段——``execute_rollback`` 拿到
``GuardVerdict`` 之后，真的把 ``ApplyResult`` 系列携带的回滚位落进
``ActiveStateStore``，并产出可审计的 ``RollbackRecord``。

覆盖四个层级各自的回滚位形状（L-A/L-C 是 ``Playbook``、L-B 是版本号
``int``、L-D 是 ``ToolRollback`` 二选一），以及跨层级共用的性质：健康
不回滚、幂等、``applied=False``/回滚位缺失 fail loud。
"""
import pytest
from types import SimpleNamespace

from thor.engine.contracts import (
    ApprovalRule, CandidateAction, ContractError, ExpectedEffect, Playbook,
    ToolSpec, Trigger,
)
from thor.engine.rsi.apply import ApplyResult
from thor.engine.rsi.code_path import ToolCodeApplyResult, ToolRollback
from thor.engine.rsi.guard_metrics import GuardBreach, GuardVerdict
from thor.engine.rsi.rollback import (InMemoryActiveStateStore,
                                     execute_rollback)
from thor.engine.rsi.structure_path import StructureApplyResult
from thor.engine.rsi.text_path import TextApplyResult
# Rollback is an engine-unit contract. Build real, domain-neutral Thor
# contracts here instead of importing a Commerce pack merely to seed values.
# Retain the fixture namespace so every original rollback assertion stays exact.
cr = SimpleNamespace(PLAYBOOK_ID="alpha.rollback.playbook")


def _playbook(version, threshold):
    return Playbook(
        id=cr.PLAYBOOK_ID, version=version, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", f"rate >= {threshold}"),
        activation_lag="1h", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool="alpha.rollback.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.delta",
                                       direction="up", min_delta=1000.0))


PLAYBOOK_V1 = _playbook(version=1, threshold=0.3)
PLAYBOOK_V2 = _playbook(version=2, threshold=0.35)
TOOL_V1 = ToolSpec(
    name="alpha.rollback.adjust", version=1, domain="alpha",
    description="Generic rollback fixture",
    input_schema={"type": "object"}, output_schema={"type": "object"},
    risk="medium", approval=ApprovalRule.never(), reversibility="reversible",
    idempotency_key="alpha-rollback-{run_id}")
TOOL_V2 = None


def _tool_v2_of(tool_v1):
    from dataclasses import replace
    return replace(tool_v1, version=tool_v1.version + 1)


BREACH = GuardBreach(signal="conversion_rate", baseline=0.20, current=0.05,
                     degradation=0.15, allowed=0.02)
VERDICT_BREACH = GuardVerdict(breaches=(BREACH,), checked=1)
VERDICT_HEALTHY = GuardVerdict(breaches=(), checked=1)


# ------------------------------------------------------------------- L-A


def test_healthy_verdict_returns_none_and_does_not_touch_store():
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    result = ApplyResult(applied=True, reason="applied",
                         old_playbook=PLAYBOOK_V1, new_playbook=PLAYBOOK_V2,
                         eval_report=None)

    record = execute_rollback(VERDICT_HEALTHY, result, env="sim",
                              target_id=cr.PLAYBOOK_ID, store=store)

    assert record is None
    assert store.get_active("sim", cr.PLAYBOOK_ID) is PLAYBOOK_V2  # 未被动过


def test_la_breach_switches_store_back_to_old_playbook():
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    result = ApplyResult(applied=True, reason="applied",
                         old_playbook=PLAYBOOK_V1, new_playbook=PLAYBOOK_V2,
                         eval_report=None)

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id=cr.PLAYBOOK_ID, store=store)

    assert record is not None
    assert record.level == "L-A"
    assert record.already_applied is False
    assert record.breaches == (BREACH,)
    assert cr.PLAYBOOK_ID in record.rolled_back_to
    assert "v1" in record.rolled_back_to
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.id == PLAYBOOK_V1.id and active.version == 1


def test_la_rollback_is_idempotent_on_repeat_trigger():
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    result = ApplyResult(applied=True, reason="applied",
                         old_playbook=PLAYBOOK_V1, new_playbook=PLAYBOOK_V2,
                         eval_report=None)

    first = execute_rollback(VERDICT_BREACH, result, env="sim",
                             target_id=cr.PLAYBOOK_ID, store=store)
    second = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id=cr.PLAYBOOK_ID, store=store)

    assert first.already_applied is False
    assert second.already_applied is True
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.id == PLAYBOOK_V1.id and active.version == 1  # 没有二次生效


def test_env_isolation_prod_and_sim_do_not_leak():
    store = InMemoryActiveStateStore()
    store.set_active("prod", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    result = ApplyResult(applied=True, reason="applied",
                         old_playbook=PLAYBOOK_V1, new_playbook=PLAYBOOK_V2,
                         eval_report=None)

    execute_rollback(VERDICT_BREACH, result, env="prod",
                     target_id=cr.PLAYBOOK_ID, store=store)

    assert store.get_active("prod", cr.PLAYBOOK_ID).version == 1
    assert store.get_active("sim", cr.PLAYBOOK_ID).version == 2  # 未被 prod 回滚波及


def test_la_refuses_to_roll_back_an_apply_that_never_took_effect():
    store = InMemoryActiveStateStore()
    result = ApplyResult(applied=False, reason="eval_gate_failed",
                         old_playbook=PLAYBOOK_V1, new_playbook=None,
                         eval_report=None)

    with pytest.raises(ContractError, match="applied=False"):
        execute_rollback(VERDICT_BREACH, result, env="sim",
                         target_id=cr.PLAYBOOK_ID, store=store)


# ------------------------------------------------------------------- L-B


def test_lb_breach_switches_store_back_to_parent_version():
    store = InMemoryActiveStateStore()
    store.set_active("sim", "commerce.prompt.recovery", 2)
    result = TextApplyResult(applied=True, reason="applied", variant=None,
                             gate_report=None, rollback_to_version=1)

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id="commerce.prompt.recovery",
                              store=store)

    assert record.level == "L-B"
    assert record.already_applied is False
    assert store.get_active("sim", "commerce.prompt.recovery") == 1


def test_lb_idempotent_when_already_at_target_version():
    store = InMemoryActiveStateStore()
    store.set_active("sim", "commerce.prompt.recovery", 1)  # 已经在回滚位
    result = TextApplyResult(applied=True, reason="applied", variant=None,
                             gate_report=None, rollback_to_version=1)

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id="commerce.prompt.recovery",
                              store=store)

    assert record.already_applied is True
    assert store.get_active("sim", "commerce.prompt.recovery") == 1


# ------------------------------------------------------------------- L-C


def test_lc_breach_switches_store_back_to_old_playbook():
    store = InMemoryActiveStateStore()
    store.set_active("sim", cr.PLAYBOOK_ID, PLAYBOOK_V2)
    result = StructureApplyResult(applied=True, reason="applied", change=None,
                                  gate_report=None, rollback=PLAYBOOK_V1)

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id=cr.PLAYBOOK_ID, store=store)

    assert record.level == "L-C"
    active = store.get_active("sim", cr.PLAYBOOK_ID)
    assert active.version == 1


# ------------------------------------------------------------------- L-D


def test_ld_restore_switches_store_back_to_old_tool():
    tool_v1 = TOOL_V1
    tool_v2 = _tool_v2_of(tool_v1)
    store = InMemoryActiveStateStore()
    store.set_active("sim", tool_v1.name, tool_v2)
    result = ToolCodeApplyResult(
        applied=True, reason="applied", change=None, gate_report=None,
        rollback=ToolRollback.restore(tool_v1))

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id=tool_v1.name, store=store)

    assert record.level == "L-D"
    assert "restore" in record.rolled_back_to
    active = store.get_active("sim", tool_v1.name)
    assert active.version == 1


def test_ld_deregister_switches_store_back_to_none():
    tool_v1 = TOOL_V1
    store = InMemoryActiveStateStore()
    store.set_active("sim", "commerce.coupon.brand_new", tool_v1)
    result = ToolCodeApplyResult(
        applied=True, reason="applied", change=None, gate_report=None,
        rollback=ToolRollback.deregister("commerce.coupon.brand_new"))

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id="commerce.coupon.brand_new",
                              store=store)

    assert record.already_applied is False
    assert "deregister" in record.rolled_back_to
    assert store.get_active("sim", "commerce.coupon.brand_new") is None


def test_ld_deregister_is_idempotent_when_already_absent():
    store = InMemoryActiveStateStore()  # 从未注册过，get_active 天然返回 None
    result = ToolCodeApplyResult(
        applied=True, reason="applied", change=None, gate_report=None,
        rollback=ToolRollback.deregister("commerce.coupon.brand_new"))

    record = execute_rollback(VERDICT_BREACH, result, env="sim",
                              target_id="commerce.coupon.brand_new",
                              store=store)

    assert record.already_applied is True
    assert store.get_active("sim", "commerce.coupon.brand_new") is None


# ------------------------------------------------------------------- 通用


def test_unrecognized_apply_result_type_fails_loud():
    store = InMemoryActiveStateStore()

    with pytest.raises(ContractError, match="unrecognized apply result type"):
        execute_rollback(VERDICT_BREACH, object(), env="sim",
                         target_id="x", store=store)
