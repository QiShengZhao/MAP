"""Focused T14 decision-reason and cross-service idempotency contracts."""
import pytest
from pydantic import ValidationError

from MAPstore.services.shop_order.erp_internal_api import (
    RefundApprovalIn, RefundDecisionIn, ReturnDecisionIn,
)
from MAPstore.services.shop_erp.api import (
    ShopAfterSalesDecisionIn, ShopReturnDecisionIn,
    _erp_audit_for_operation, _shop_decision_operation_key,
)


@pytest.mark.parametrize("model, payload", [
    (RefundApprovalIn, {"actor_id": "operator"}),
    (RefundDecisionIn, {"status": "rejected", "actor_id": "operator"}),
    (ReturnDecisionIn, {"actor_id": "operator"}),
])
def test_terminal_decision_requires_non_blank_reason(model, payload):
    with pytest.raises(ValidationError):
        model(**payload)


@pytest.mark.parametrize("model, payload", [
    (RefundApprovalIn, {"actor_id": "operator", "decision_reason": "   "}),
    (RefundDecisionIn, {"status": "rejected", "actor_id": "operator",
                        "decision_reason": "\t\n"}),
    (ReturnDecisionIn, {"actor_id": "operator", "decision_reason": " "}),
])
def test_terminal_decision_rejects_whitespace_reason(model, payload):
    with pytest.raises(ValidationError):
        model(**payload)


def test_terminal_decision_rejects_reason_over_1000_chars():
    with pytest.raises(ValidationError):
        RefundApprovalIn(actor_id="operator", decision_reason="x" * 1001)


def test_reason_is_trimmed_but_operation_key_is_preserved():
    decision = ReturnDecisionIn(
        actor_id="operator", decision_reason="  policy allows return  ",
        operation_key="erp:return:r-1:approved")
    assert decision.decision_reason == "policy allows return"
    assert decision.operation_key == "erp:return:r-1:approved"


@pytest.mark.parametrize("model", [ShopAfterSalesDecisionIn, ShopReturnDecisionIn])
def test_erp_decision_entrypoint_requires_the_same_reason_contract(model):
    with pytest.raises(ValidationError):
        model(decision_reason="\n\t")
    with pytest.raises(ValidationError):
        model(decision_reason="x" * 1001)


def test_erp_operation_key_is_stable():
    assert _shop_decision_operation_key("refund", "request-1", "rejected") == (
        "erp:refund:request-1:rejected")


async def test_erp_audit_operation_lookup_is_tenant_scoped(db_session):
    from MAPstore.backend.domain.erp_models import ErpAuditEvent

    db_session.add(ErpAuditEvent(
        tenant_id="seller-a", actor_id="operator", action="shop_refund.rejected",
        entity_type="refund_request", entity_id="request-1",
        after_json={"decision_reason": "证据不足"},
        metadata_json={"operation_key": "erp:refund:request-1:rejected"}))
    await db_session.commit()
    found = await _erp_audit_for_operation(
        db_session, tenant_id="seller-a", action="shop_refund.rejected",
        entity_id="request-1", operation_key="erp:refund:request-1:rejected")
    assert found is not None
    missing = await _erp_audit_for_operation(
        db_session, tenant_id="seller-b", action="shop_refund.rejected",
        entity_id="request-1", operation_key="erp:refund:request-1:rejected")
    assert missing is None
