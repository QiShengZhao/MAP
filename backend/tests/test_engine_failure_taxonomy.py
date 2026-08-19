"""engine/failure/：Failure Taxonomy 枚举契约 + 失败信号统一采集契约
（TASK 3B4-1，docs/phase3/batch3B-plan.md §6 组 3B4）。

四块断言对应任务简报「交付物」里明确要求的四条：

1. 13 类枚举齐全且与输入文档 §29 一一对应（硬编码名字防漏）。
2. 归一化性质：同错误不同 run_id/时间戳 → 同 signature；不同错误 →
   不同 signature。
3. 四来源适配各至少一例真实形态样本（取材见 ``adapters.py`` 模块头）。
4. 未知/不可归类信号 → 显式 ``UNKNOWN`` 类，绝不静默丢弃。
"""
from datetime import datetime

import pytest

from agent.engine.contracts import ContractError
from agent.engine.failure import adapters, normalize
from agent.engine.failure.contracts import (FailureSignal, FailureSource,
                                          VersionQuadruple)
from agent.engine.failure.sink import FailureSink, InMemorySink
from agent.engine.failure.taxonomy import TAXONOMY_13, FailureClass

# ``asyncio_mode = auto``（backend/pytest.ini）已经让唯一的 async 测试
# （文件末尾 sink 那条）自动被识别，不需要 ``pytestmark``——加了反而会对
# 本文件里其余全是同步的测试逐一触发 PytestWarning（"marked with
# '@pytest.mark.asyncio' but it is not an async function"），所以不加。


# ================================================================== 1
# 13 类枚举齐全且与 §29 一一对应

def test_taxonomy_has_all_13_classes_from_input_doc_section_29():
    """输入文档 §29「自动发现」原文顺序列出的 13 类失败——硬编码名字，
    枚举实现细节（成员声明顺序、增删）可以变，这份对照表必须始终能覆盖。
    """
    expected_in_order = [
        "prompt_failure", "tool_failure", "model_failure", "rag_failure",
        "memory_failure", "planning_failure", "workflow_failure", "timeout",
        "cost_explosion", "loop", "hallucination", "policy_failure",
        "business_failure",
    ]
    assert len(expected_in_order) == 13
    assert [c.value for c in TAXONOMY_13] == expected_in_order


def test_unknown_is_explicit_and_separate_from_the_13():
    """UNKNOWN 不在 §29 的 13 类之内，是本任务新增的显式兜底类——枚举
    全集必须恰好是「13 类 + UNKNOWN」，不多不少。
    """
    assert FailureClass.UNKNOWN.value == "unknown"
    assert FailureClass.UNKNOWN not in TAXONOMY_13
    assert set(FailureClass) == set(TAXONOMY_13) | {FailureClass.UNKNOWN}
    assert len(list(FailureClass)) == 14


# ================================================================== 2
# 归一化 + signature() 性质

def test_normalize_collapses_different_ids_and_timestamps():
    e1 = ("connection to database failed: tenant_id=8f3a2b1c-91a2-4e3a-"
          "9c2d-11223344aabb run_id=b1c2d3e4-5566-7788-99aa-bbccddeeff00 "
          "host=10.2.3.4:5432 at 2026-08-17T10:23:01Z timed out after 30s")
    e2 = ("connection to database failed: tenant_id=aa11bb22-cc33-dd44-"
          "ee55-ff6677889900 run_id=00112233-4455-6677-8899-aabbccddeeff "
          "host=10.9.9.9:5432 at 2026-08-17T11:05:44Z timed out after 30s")
    assert normalize.normalize_error(e1) == normalize.normalize_error(e2)


def test_normalize_collapses_different_money_amounts():
    e1 = "tenant budget exceeded: $12.3456/$10.00"
    e2 = "tenant budget exceeded: $99.0000/$50.00"
    assert normalize.normalize_error(e1) == normalize.normalize_error(e2)


def test_normalize_keeps_genuinely_different_errors_distinct():
    a = normalize.normalize_error("tenant budget exceeded: $12.00/$10.00")
    b = normalize.normalize_error("agent turn loop exceeded max_turns=30")
    assert a != b


def test_signature_same_error_different_run_id_and_occurred_at():
    """3B4-2 聚类要靠 signature 把「同一个错误的不同实例」聚到一起——
    run_id 与 occurred_at 不同不能让它们分家。
    """
    sig1 = adapters.from_run_error(
        tenant_id="t1", run_id="run-aaa",
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0),
        model_version="router-v1",
    )
    sig2 = adapters.from_run_error(
        tenant_id="t1", run_id="run-bbb",
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 12, 30, 0),
        model_version="router-v1",
    )
    assert sig1.run_id != sig2.run_id
    assert sig1.occurred_at != sig2.occurred_at
    assert sig1.signature() == sig2.signature()


def test_signature_differs_when_version_quadruple_differs():
    """同一段错误文本，版本四元组不同 → signature 必须不同——否则 3B4-2
    没法区分"改版前"和"改版后"的同一个错误。
    """
    kwargs = dict(tenant_id="t1", run_id="run-1",
                  error="agent turn loop exceeded max_turns=30")
    sig1 = adapters.from_run_error(**kwargs, model_version="router-v1")
    sig2 = adapters.from_run_error(**kwargs, model_version="router-v2")
    assert sig1.signature() != sig2.signature()


def test_signature_differs_for_genuinely_different_errors():
    sig1 = adapters.from_run_error(
        tenant_id="t1", run_id="r1",
        error="tenant budget exceeded: $12.00/$10.00")
    sig2 = adapters.from_run_error(
        tenant_id="t1", run_id="r1",
        error="agent turn loop exceeded max_turns=30")
    assert sig1.signature() != sig2.signature()


# ================================================================== 3
# 四来源适配 —— 各至少一例真实形态样本
# 样本取材见 agent/engine/failure/adapters.py 模块头引用的
# file:line；这里逐一核对映射结果落在预期字段上。

def test_from_run_error_real_sample():
    """取材：domain/models.py Run.error + execution/runner.py:328
    ``f"guardrail blocked: {e}"``，e 是 platform_services/usage.py:77
    抛出的 ``GuardrailBlocked("daily token quota exceeded")``。
    """
    sig = adapters.from_run_error(
        tenant_id="t1", run_id="run-1",
        error="guardrail blocked: daily token quota exceeded",
    )
    assert sig.source is FailureSource.RUN_ERROR
    assert sig.failure_class is FailureClass.COST_EXPLOSION
    assert sig.raw_error == "guardrail blocked: daily token quota exceeded"
    assert sig.tenant_id == "t1" and sig.run_id == "run-1"


def test_from_run_error_max_turns_sample_classified_as_loop():
    """取材：execution/runner.py:794-795
    ``raise TimeoutError(f"agent turn loop exceeded max_turns={max_turns}")``。
    """
    sig = adapters.from_run_error(
        tenant_id="t1", run_id="run-1",
        error="agent turn loop exceeded max_turns=30",
    )
    assert sig.failure_class is FailureClass.LOOP


def test_from_tool_blocked_real_sample():
    """取材：runtime/guardrails.py ``raise GuardrailBlocked("SSRF: private
    network access denied")``，经 execution/runner.py:931
    ``emit(db, "tool.blocked", {"name": call.name, "reason": str(e)})``
    发出的事件负载形态。
    """
    payload = {"name": "http.fetch",
              "reason": "SSRF: private network access denied"}
    sig = adapters.from_tool_blocked(
        tenant_id="t1", run_id="run-1", payload=payload)
    assert sig.source is FailureSource.TOOL_BLOCKED
    assert sig.failure_class is FailureClass.POLICY_FAILURE
    assert sig.detail["tool_name"] == "http.fetch"
    assert "ssrf" in sig.normalized_error


def test_from_critic_blocked_real_sample():
    """取材：execution/runner.py:1033-1035
    ``emit(db, "critic.blocked", {"name": call.name,
    "reason": objection.reason, "confidence": objection.confidence})``。
    """
    payload = {"name": "refund.issue",
              "reason": "amount exceeds policy limit without human review",
              "confidence": 0.92}
    sig = adapters.from_critic_blocked(
        tenant_id="t1", run_id="run-1", payload=payload)
    assert sig.source is FailureSource.CRITIC_BLOCKED
    assert sig.failure_class is FailureClass.POLICY_FAILURE
    assert sig.detail["confidence"] == 0.92


def test_from_risk_incident_real_sample():
    """取材：domain/models.py RiskIncident 字段形态 + risk/engine.py:265-278
    ``_persist_incident`` 落库时的字段组合。这个真实样本关键词表判不出
    具体子类，落 UNKNOWN——同时验证 3B4-1「未知信号不静默丢弃」这条
    硬约束在第四个来源上同样成立（见本文件第 4 部分）。
    """
    sig = adapters.from_risk_incident(
        tenant_id="t1", incident_id="inc-1", rule_name="abnormal_spend_rate",
        severity="critical", action="pause",
        context={"spend_last_hour_usd": 480.5, "threshold_usd": 100.0},
    )
    assert sig.source is FailureSource.RISK_INCIDENT
    assert sig.failure_class is FailureClass.UNKNOWN
    assert sig.detail["incident_id"] == "inc-1"
    assert sig.detail["context"]["threshold_usd"] == 100.0


def test_from_risk_incident_uses_context_run_id_when_not_passed_explicitly():
    sig = adapters.from_risk_incident(
        tenant_id="t1", incident_id="inc-2", rule_name="x",
        severity="warning", action="flag", context={"run_id": "run-42"},
    )
    assert sig.run_id == "run-42"


def test_from_risk_incident_run_id_empty_when_not_run_scoped():
    """风控事件未必绑定单次运行（比如租户级窗口统计触发）——run_id 允许
    为空串，不强求非空。
    """
    sig = adapters.from_risk_incident(
        tenant_id="t1", incident_id="inc-3", rule_name="x",
        severity="warning", action="flag", context={},
    )
    assert sig.run_id == ""


# ================================================================== 4
# 未知/不可归类信号 → 显式 UNKNOWN，绝不静默丢弃

@pytest.mark.parametrize("source", list(FailureSource))
def test_classify_falls_back_to_unknown_never_none_for_any_source(source):
    """关键词表命中不了时，不论来源是什么，``classify()`` 必须返回一个
    真实的 ``FailureClass`` 成员（``UNKNOWN``），不能返回 ``None``、不能
    抛异常、更不能悄悄不给结论。
    """
    result = normalize.classify(
        source, "a completely novel failure shape nobody has seen before")
    assert result is FailureClass.UNKNOWN


def test_run_error_unclassifiable_signal_still_produces_a_full_signal():
    """分类不出来 ≠ 信号消失：适配器必须照常返回一个字段齐全的
    FailureSignal，只是 failure_class 诚实地落 UNKNOWN。
    """
    sig = adapters.from_run_error(
        tenant_id="t1", run_id="run-1",
        error="segmentation fault in native extension xyz",
    )
    assert sig is not None
    assert isinstance(sig, FailureSignal)
    assert sig.failure_class is FailureClass.UNKNOWN
    assert sig.raw_error == "segmentation fault in native extension xyz"
    assert sig.normalized_error  # 归一化后仍是非空字符串，没有被吞掉


# ================================================================== 契约校验 / sink

def test_failure_signal_rejects_empty_tenant_id():
    with pytest.raises(ContractError):
        FailureSignal(
            source=FailureSource.RUN_ERROR, failure_class=FailureClass.UNKNOWN,
            tenant_id="", run_id="r1", occurred_at=datetime.utcnow(),
            raw_error="x", normalized_error="x",
        )


def test_failure_signal_rejects_non_enum_source():
    with pytest.raises(ContractError):
        FailureSignal(
            source="run_error",  # 字符串本身不是 FailureSource 枚举实例
            failure_class=FailureClass.UNKNOWN,
            tenant_id="t1", run_id="r1", occurred_at=datetime.utcnow(),
            raw_error="x", normalized_error="x",
        )


def test_default_version_quadruple_is_all_empty():
    sig = adapters.from_run_error(tenant_id="t1", run_id="r1", error="x")
    assert sig.versions == VersionQuadruple()
    assert sig.versions.as_tuple() == ("", "", "", "")


async def test_in_memory_sink_records_signal_and_satisfies_protocol():
    sink: FailureSink = InMemorySink()
    assert isinstance(sink, FailureSink)  # runtime_checkable Protocol
    sig = adapters.from_run_error(tenant_id="t1", run_id="r1", error="x")
    await sink.record(sig)
    assert sink.signals == [sig]
