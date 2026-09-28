"""平台售后队列只允许真实申请与合法的平台审核动作。"""
from datetime import datetime

from integration.legacy.routes_platform_commerce import _is_platform_after_sales_write
from integration.legacy.routes_platform_commerce import _record_after_sales_audit
from thor.api.deps import AuthContext
from MAPstore.services.shop_order.platform_admin_api import _return_admin
from starlette.requests import Request
from starlette.responses import Response
import json
import pytest


def test_platform_after_sales_write_allowlist_is_narrow():
    assert _is_platform_after_sales_write(
        "/v1/platform/returns/r-1/reject", "POST")
    assert _is_platform_after_sales_write(
        "/v1/platform/refund-requests/f-1/approve", "POST")
    assert not _is_platform_after_sales_write(
        "/v1/platform/orders/o-1/refund", "POST")
    assert not _is_platform_after_sales_write(
        "/v1/platform/returns/r-1/reject", "GET")
    assert not _is_platform_after_sales_write(
        "/v1/platform/returns/r-1/delete", "POST")


def test_platform_return_dto_exposes_order_owned_audit_fact():
    created = datetime(2026, 9, 11, 1, 2, 3)
    reviewed = datetime(2026, 9, 11, 2, 3, 4)

    class Row:
        id = "r-1"
        tenant_id = "merchant-a"
        rma_no = "RMA-A-1"
        order_id = "o-1"
        status = "rejected"
        reason = "not as described"
        items = []
        refund_amount_cents = 0
        restock = False
        return_address = {}
        carrier = ""
        tracking_no = ""
        note = "policy"
        refund_id = ""
        created_at = created
        received_at = None
        refunded_at = None
        reviewed_by = "platform-admin"
        approved_at = None
        updated_at = reviewed

    dto = _return_admin(Row(), buyer_email="buyer@example.com")
    assert dto["tenant_id"] == "merchant-a"
    assert dto["audit"] == {
        "decision": "rejected", "actor_id": "platform-admin",
        "decided_at": reviewed.isoformat(),
    }


@pytest.mark.asyncio
async def test_platform_after_sales_audit_keeps_decision_reason(monkeypatch):
    seen = {}

    async def record_audit(**kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(
        "integration.legacy.routes_platform_commerce.erp_events_client.record_audit",
        record_audit)
    body = json.dumps({"reason": "duplicate shipment"}).encode()
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request({"type": "http", "method": "POST",
                       "path": "/v1/platform/refund-requests/r-1/reject",
                       "headers": [], "query_string": b""}, receive)
    await _record_after_sales_audit(
        request,
        AuthContext(user_id="platform-admin", tenant_id="platform",
                    role="owner", is_platform_admin=True),
        Response('{"status":"rejected"}', media_type="application/json"),
    )
    assert seen["metadata"]["decision_reason"] == "duplicate shipment"
