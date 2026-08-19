"""结构化证据链的不变量测试（批次 F，plan.md §2.3 交付第 4 条）。

守的不变量：env 必须显式声明（sim/prod 隔离是硬规则）、没批就不该有执行
结果（防「先斩后奏被记成正常证据」）、Critic「跑没跑」与「说了什么」是
两个独立字段（否则「没跑」和「跑过无异议」在证据上不可区分，Critic 门禁
就不可审计）、``to_dict``/``from_dict`` 往返无损（这是落 ``RunEvent.payload``
的序列化面）、``from_dict`` 纯数据重建不触发外部读取（回放性的前提）。

测试里的域名/工具名用 "alpha.*" 这类中性命名，避免与真实 domain
（commerce/seo）混淆，也顺带保持与引擎层「禁止领域字面量」的扫描测试
（test_engine_contracts.py::test_engine_layer_contains_no_domain_literals）
同样的中性风格。
"""
import pytest

from agent.engine.contracts import ContractError, Snapshot
from agent.engine.harness.evidence import (
    CriticObjection, EvidenceRecord, ToolCallEvidence,
)


def _snapshot(**over) -> Snapshot:
    base = dict(
        signals={"alpha.margin": 0.18},
        memory_hits=({"id": "m1", "content": "past decision"},),
        objective_id="alpha.obj1",
        available_tools=("alpha.pricing.set",),
        playbook_id="alpha.pricing.recover",
        playbook_version=2,
        clock="2026-08-16T00:00:00Z",
    )
    base.update(over)
    return Snapshot(**base)


def _tool_call(**over) -> ToolCallEvidence:
    base = dict(
        name="alpha.pricing.set", version=1, args={"price_cents": 1999},
        result={"status": "ok"}, approval_required=False,
        approval_obtained=False,
    )
    base.update(over)
    return ToolCallEvidence(**base)


def _record(**over) -> EvidenceRecord:
    base = dict(
        snapshot=_snapshot(),
        reasoning="margin below threshold, recovering via price adjustment",
        tool_calls=(_tool_call(),),
        critic=None,
        critic_ran=False,
        env="sim",
        run_id="run-1",
        playbook_id="alpha.pricing.recover",
        playbook_version=2,
        created_at="2026-08-16T00:00:01Z",
    )
    base.update(over)
    return EvidenceRecord(**base)


# ------------------------------------------------------------------ env 隔离

def test_env_is_required_and_has_no_default():
    with pytest.raises(ContractError, match="env"):
        _record(env="")


def test_env_sim_and_prod_are_both_valid():
    assert _record(env="sim").env == "sim"
    assert _record(env="prod").env == "prod"


# ------------------------------------------------------------------ 未批却有结果

def test_unapproved_call_with_result_is_rejected():
    """没批就不该有执行结果——防「先斩后奏被记成正常证据」。"""
    with pytest.raises(ContractError, match="approval"):
        _tool_call(approval_required=True, approval_obtained=False,
                   result={"status": "ok"})


def test_unapproved_call_without_result_is_accepted():
    """没批也没执行（正常等待审批中）不该被拒绝——result 为 None 才是
    未执行的诚实记录。"""
    tc = _tool_call(approval_required=True, approval_obtained=False,
                    result=None)
    assert tc.result is None


def test_approved_call_with_result_is_accepted():
    tc = _tool_call(approval_required=True, approval_obtained=True,
                    result={"status": "ok"})
    assert tc.result == {"status": "ok"}


def test_call_not_requiring_approval_may_have_result():
    tc = _tool_call(approval_required=False, approval_obtained=False,
                    result={"status": "ok"})
    assert tc.result == {"status": "ok"}


# ------------------------------------------------------------------ critic 槽位

def test_critic_slot_can_be_empty():
    rec = _record(critic=None, critic_ran=False)
    assert rec.critic is None
    assert rec.critic_ran is False
    assert rec.to_dict()["critic"] is None


def test_critic_slot_can_be_filled():
    critic = CriticObjection(reason="risk exceeds guard", confidence=0.7)
    rec = _record(critic=critic, critic_ran=True)
    assert rec.critic.reason == "risk exceeds guard"
    assert rec.to_dict()["critic"] == {"reason": "risk exceeds guard",
                                        "confidence": 0.7}


def test_critic_objection_requires_reason():
    with pytest.raises(ContractError, match="reason"):
        CriticObjection(reason="", confidence=0.5)


def test_critic_objection_confidence_must_be_in_unit_range():
    with pytest.raises(ContractError, match="confidence"):
        CriticObjection(reason="risk", confidence=1.5)
    with pytest.raises(ContractError, match="confidence"):
        CriticObjection(reason="risk", confidence=-0.1)


# ------------------------------------------------------------------ critic 三态

def test_critic_three_states_are_all_representable_and_round_trip():
    """三态各自可表示且往返无损：没跑 / 跑过无异议 / 跑过且反对。"""
    not_run = _record(critic=None, critic_ran=False)
    ran_clean = _record(critic=None, critic_ran=True)
    ran_objected = _record(
        critic=CriticObjection(reason="quota near cap", confidence=0.6),
        critic_ran=True)

    for rec in (not_run, ran_clean, ran_objected):
        restored = EvidenceRecord.from_dict(rec.to_dict())
        assert restored.critic_ran == rec.critic_ran
        assert (restored.critic is None) == (rec.critic is None)
        if rec.critic is not None:
            assert restored.critic.reason == rec.critic.reason
            assert restored.critic.confidence == rec.critic.confidence
        assert restored.to_dict() == rec.to_dict()

    # 三态两两在序列化面上可区分——这正是本次修复要修的证据缺口。
    assert not_run.to_dict() != ran_clean.to_dict()
    assert ran_clean.to_dict() != ran_objected.to_dict()


def test_critic_ran_false_with_objection_is_rejected():
    """有反对意见却说 Critic 没跑过——自相矛盾的证据，必须在构造期炸出来。"""
    with pytest.raises(ContractError, match="critic_ran"):
        _record(critic=CriticObjection(reason="risk", confidence=0.5),
               critic_ran=False)


def test_from_dict_still_enforces_critic_ran_invariant():
    data = _record(critic=CriticObjection(reason="risk", confidence=0.5),
                   critic_ran=True).to_dict()
    data["critic_ran"] = False
    with pytest.raises(ContractError, match="critic_ran"):
        EvidenceRecord.from_dict(data)


# ------------------------------------------------------------------ 往返无损

def test_round_trip_without_critic_preserves_all_fields():
    rec = _record(critic=None)
    restored = EvidenceRecord.from_dict(rec.to_dict())

    assert restored.env == rec.env
    assert restored.run_id == rec.run_id
    assert restored.playbook_id == rec.playbook_id
    assert restored.playbook_version == rec.playbook_version
    assert restored.created_at == rec.created_at
    assert restored.reasoning == rec.reasoning
    assert restored.critic is None
    assert restored.snapshot.to_dict() == rec.snapshot.to_dict()
    assert len(restored.tool_calls) == len(rec.tool_calls)
    for a, b in zip(restored.tool_calls, rec.tool_calls):
        assert a.to_dict() == b.to_dict()
    assert restored.to_dict() == rec.to_dict()


def test_round_trip_with_critic_preserves_objection():
    critic = CriticObjection(reason="quota near cap", confidence=0.42)
    rec = _record(critic=critic, critic_ran=True, tool_calls=(
        _tool_call(approval_required=True, approval_obtained=True,
                  result={"status": "ok"}),
        _tool_call(name="alpha.pricing.preview", version=3,
                  args={}, result=None, approval_required=True,
                  approval_obtained=False),
    ))
    restored = EvidenceRecord.from_dict(rec.to_dict())

    assert restored.critic is not None
    assert restored.critic.reason == critic.reason
    assert restored.critic.confidence == critic.confidence
    assert restored.to_dict() == rec.to_dict()


# ------------------------------------------------------------------ from_dict fail loud

def test_from_dict_rejects_missing_top_level_field():
    data = _record().to_dict()
    del data["env"]
    with pytest.raises(ContractError, match="missing field"):
        EvidenceRecord.from_dict(data)


def test_from_dict_rejects_missing_snapshot_field():
    data = _record().to_dict()
    del data["snapshot"]["objective_id"]
    with pytest.raises(ContractError, match="missing field"):
        EvidenceRecord.from_dict(data)


def test_from_dict_rejects_missing_tool_call_field():
    data = _record().to_dict()
    del data["tool_calls"][0]["name"]
    with pytest.raises(ContractError, match="missing field"):
        EvidenceRecord.from_dict(data)


def test_from_dict_rejects_malformed_critic():
    data = _record(critic=CriticObjection(reason="x", confidence=0.1),
                  critic_ran=True).to_dict()
    del data["critic"]["confidence"]
    with pytest.raises(ContractError, match="missing field"):
        EvidenceRecord.from_dict(data)


def test_from_dict_still_enforces_construction_invariants():
    """from_dict 不是绕过校验的后门——畸形数据（env 为空）照样在构造期炸。"""
    data = _record().to_dict()
    data["env"] = ""
    with pytest.raises(ContractError, match="env"):
        EvidenceRecord.from_dict(data)


def test_from_dict_still_enforces_unapproved_result_invariant():
    data = _record(tool_calls=(
        _tool_call(approval_required=True, approval_obtained=True,
                  result={"status": "ok"}),
    )).to_dict()
    # 手工伪造一份"没批却有结果"的畸形负载，模拟被篡改/写错的证据
    data["tool_calls"][0]["approval_obtained"] = False
    with pytest.raises(ContractError, match="approval"):
        EvidenceRecord.from_dict(data)


# ------------------------------------------------------------------ 嵌套 Snapshot 自包含

def test_nested_snapshot_is_self_contained_after_round_trip():
    rec = _record(snapshot=_snapshot(
        signals={"alpha.margin": 0.11, "alpha.quota": 42.0},
        memory_hits=({"id": "m1", "content": "a"}, {"id": "m2", "content": "b"}),
    ))
    data = rec.to_dict()
    restored = EvidenceRecord.from_dict(data)
    assert restored.snapshot.signals == {"alpha.margin": 0.11,
                                          "alpha.quota": 42.0}
    assert restored.snapshot.memory_hits == (
        {"id": "m1", "content": "a"}, {"id": "m2", "content": "b"})
    assert restored.snapshot.playbook_version == 2


def test_playbook_version_must_be_positive():
    with pytest.raises(ContractError, match="playbook_version"):
        _record(playbook_version=0)


def test_tool_call_requires_name_and_valid_version():
    with pytest.raises(ContractError, match="name"):
        _tool_call(name="")
    with pytest.raises(ContractError, match="version"):
        _tool_call(version=0)
