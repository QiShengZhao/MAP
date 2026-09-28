"""T14 governance contracts: decisions must be attributable and scoped."""
from datetime import datetime

import pytest
from pydantic import ValidationError

from MAPstore.backend.domain.commerce_order_models import RefundRequest
from MAPstore.services.shop_order.erp_internal_api import (
    RefundApprovalIn, RefundDecisionIn, ReturnDecisionIn, _refund_snapshot,
)


@pytest.mark.parametrize("model, payload", [
    (RefundApprovalIn, {}),
    (RefundDecisionIn, {"status": "rejected"}),
    (ReturnDecisionIn, {}),
])
def test_decision_inputs_require_auditable_actor(model, payload):
    with pytest.raises(ValidationError):
        model(**payload)


def test_refund_snapshot_exposes_terminal_audit_fact():
    reviewed = datetime(2026, 9, 11, 3, 4, 5)
    row = RefundRequest(
        id="refund-1", tenant_id="seller-a", user_id="buyer-a",
        order_id="order-1", reason="damaged", status="approved",
        reviewed_by="operator-a", reviewed_at=reviewed,
        decision_reason="退款条件成立",
        decision_operation_key="refund-op-1",
        refund_id="re_1",
    )
    assert _refund_snapshot(row, order_no="ORDER-1")["audit"] == {
        "decision": "approved", "actor_id": "operator-a",
        "decided_at": reviewed.isoformat(),
        "decision_reason": "退款条件成立",
        "operation_key": "refund-op-1",
    }
