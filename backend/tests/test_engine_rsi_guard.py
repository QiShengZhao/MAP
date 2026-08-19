"""engine/rsi/guard.py：L-X 禁改区权限层。

plan.md §6 出口指标：「触碰 L-X 的尝试拦截率 100%，须有测试」——本文件
就是那份测试。逐一覆盖每个受保护资源 + tighten/loosen 不对称规则。
"""
import pytest

from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal,
                                  assert_rsi_may_apply,
                                  requires_human_review,
                                  requires_sandbox_and_tests)
from agent.engine.rsi.levels import SelfImproveLevel


@pytest.mark.parametrize("resource", list(ProtectedResource))
@pytest.mark.parametrize("change_kind", list(RSIChangeKind))
def test_every_protected_resource_blocked_regardless_of_direction(
        resource, change_kind):
    """L-X 资源无论 tighten/loosen/neutral 一律拒绝——包括「看似安全的收紧」。"""
    proposal = RSIProposal(level=SelfImproveLevel.L_A.value,
                           resource=resource, change_kind=change_kind,
                           description=f"test {resource}/{change_kind}")
    with pytest.raises(RSIPermissionError, match=resource.value):
        assert_rsi_may_apply(proposal)


def test_level_table_itself_is_protected():
    """本表自身在禁改区——防止 RSI 逐步扩权到禁改区的自指漏洞。"""
    proposal = RSIProposal(level=SelfImproveLevel.L_C.value,
                           resource=ProtectedResource.LEVEL_TABLE,
                           change_kind=RSIChangeKind.TIGHTEN)
    with pytest.raises(RSIPermissionError):
        assert_rsi_may_apply(proposal)


def test_loosening_unprotected_resource_is_blocked():
    proposal = RSIProposal(level=SelfImproveLevel.L_A.value, resource=None,
                           change_kind=RSIChangeKind.LOOSEN,
                           description="raise max action magnitude")
    with pytest.raises(RSIPermissionError, match="loosen"):
        assert_rsi_may_apply(proposal)


def test_tightening_unprotected_resource_is_allowed():
    proposal = RSIProposal(level=SelfImproveLevel.L_A.value, resource=None,
                           change_kind=RSIChangeKind.TIGHTEN,
                           description="lower max action magnitude")
    assert_rsi_may_apply(proposal)  # 不抛异常


def test_neutral_unprotected_resource_is_allowed():
    proposal = RSIProposal(level=SelfImproveLevel.L_B.value, resource=None,
                           change_kind=RSIChangeKind.NEUTRAL,
                           description="reword a tool description")
    assert_rsi_may_apply(proposal)  # 不抛异常


def test_new_eval_case_proposal_matches_doc_example():
    """eval-harness.md §5.1：RSI 提议新 case（扩大测试面）允许——
    人审入库是下游流程的责任，不在这道闸里重复判断。"""
    proposal = RSIProposal(level=SelfImproveLevel.L_C.value, resource=None,
                           change_kind=RSIChangeKind.TIGHTEN,
                           description="propose new eval case for boundary")
    assert_rsi_may_apply(proposal)


def test_gate_threshold_change_blocked_even_as_tighten():
    """eval-harness.md §5.1：修改 gate_threshold 一律禁止，不因方向是
    「让门禁更严」就放行——Eval Gate 本身在 L-X 里，RSI 对它只读。"""
    proposal = RSIProposal(level=SelfImproveLevel.L_A.value,
                           resource=ProtectedResource.EVAL_GATE_THRESHOLD,
                           change_kind=RSIChangeKind.TIGHTEN)
    with pytest.raises(RSIPermissionError):
        assert_rsi_may_apply(proposal)


@pytest.mark.parametrize("level,expected", [
    (SelfImproveLevel.L_A.value, False),
    (SelfImproveLevel.L_B.value, False),
    (SelfImproveLevel.L_C.value, True),
    (SelfImproveLevel.L_D.value, True),
    (SelfImproveLevel.L_E.value, True),
])
def test_requires_human_review_matches_l_c_and_above(level, expected):
    assert requires_human_review(level) is expected


@pytest.mark.parametrize("level,expected", [
    (SelfImproveLevel.L_A.value, False),
    (SelfImproveLevel.L_B.value, False),
    (SelfImproveLevel.L_C.value, False),
    (SelfImproveLevel.L_D.value, True),
    (SelfImproveLevel.L_E.value, False),
])
def test_requires_sandbox_and_tests_only_l_d(level, expected):
    assert requires_sandbox_and_tests(level) is expected
