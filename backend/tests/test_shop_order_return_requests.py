"""Order-owned merchant return-request RPC contract and isolation tests."""
import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from thor_platform.config import settings
from thor.platform.infra.internal_service_auth import build_internal_context_headers
from MAPstore.backend.domain.commerce_order_models import Order, RefundRequest, ReturnRequest
from MAPstore.services.shop_order.main import app as order_app

from backend.tests.test_after_sales_readiness import _login


async def _seed_return(db, seller: str, suffix: str, status: str = "requested"):
    order = Order(
        tenant_id=f"buyer-{suffix}", seller_tenant_id=seller,
        user_id=f"user-{suffix}", order_no=f"RETURN-{suffix}",
        status="paid", total_cents=2000,
    )
    db.add(order)
    await db.flush()
    row = ReturnRequest(
        tenant_id=seller, user_id=order.user_id, order_id=order.id,
        rma_no=f"RMA-{suffix}", status=status, reason="尺寸不合适",
        return_address={"line1": "100 Return Road", "city": "Shenzhen", "country": "CN"},
    )
    db.add(row)
    await db.flush()
    return row


async def _internal_client():
    class SignedClient(AsyncClient):
        async def request(self, method, url, **kwargs):
            path = httpx.URL(url).path
            if method.upper() == "POST" and path.startswith(
                    "/internal/orders/") and ("refund-requests" in path or
                                                "return-requests" in path):
                params = kwargs.get("params") or {}
                body = kwargs.get("json") or {}
                headers = dict(kwargs.get("headers") or {})
                if "x-internal-signature" not in {
                        str(key).lower() for key in headers}:
                    headers.update(build_internal_context_headers(
                        method=method, path=path,
                        tenant_id=params.get("tenant_id", ""),
                        operator_id=body.get("actor_id") or "actor-a"))
                kwargs["headers"] = headers
            return await super().request(method, url, **kwargs)

    return SignedClient(
        transport=ASGITransport(app=order_app),
        base_url="http://shop-order",
        headers={"x-internal-token": settings.INTERNAL_TOKEN},
    )


async def test_return_rpc_is_paginated_scoped_and_stateful(client, db_session):
    seller_a, _ = await _login(client, db_session, "returns-a@example.com", "Returns A")
    seller_b, _ = await _login(client, db_session, "returns-b@example.com", "Returns B")
    first = await _seed_return(db_session, seller_a.id, "a-1")
    second = await _seed_return(db_session, seller_a.id, "a-2")
    other = await _seed_return(db_session, seller_b.id, "b-1")
    await db_session.commit()

    async with await _internal_client() as rpc:
        denied = await rpc.get("/internal/orders/return-requests", params={"tenant_id": seller_a.id}, headers={"x-internal-token": "wrong"})
        assert denied.status_code == 403

        page = await rpc.get("/internal/orders/return-requests", params={"tenant_id": seller_a.id, "status": "requested", "page": 1, "page_size": 1})
        assert page.status_code == 200
        body = page.json()
        assert body["total"] == 2
        assert body["has_more"] is True
        assert len(body["returns"]) == 1
        assert body["returns"][0]["tenant_id"] == seller_a.id

        cross = await rpc.get(f"/internal/orders/return-requests/{other.id}", params={"tenant_id": seller_a.id})
        assert cross.status_code == 404
        cross_action = await rpc.post(f"/internal/orders/return-requests/{other.id}/reject", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "跨租户不应可见", "operation_key": "cross-tenant"})
        assert cross_action.status_code == 404

        missing_actor = await rpc.post(
            f"/internal/orders/return-requests/{first.id}/approve",
            params={"tenant_id": seller_a.id},
            json={"return_address": {"line1": "100 Return Road"}},
        )
        assert missing_actor.status_code == 422

        approved = await rpc.post(f"/internal/orders/return-requests/{first.id}/approve", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "符合退货政策", "operation_key": "return-approve-a-1"})
        assert approved.status_code == 200
        approved_body = approved.json()
        assert approved_body["status"] == "approved"
        assert approved_body["reviewed_by"] == "actor-a"
        assert approved_body["audit"] == {
            "decision": "approved", "actor_id": "actor-a",
            "decided_at": approved_body["approved_at"],
            "decision_reason": "符合退货政策",
            "operation_key": "return-approve-a-1",
        }

        duplicate = await rpc.post(f"/internal/orders/return-requests/{first.id}/approve", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "符合退货政策", "operation_key": "return-approve-a-1"})
        assert duplicate.status_code == 200 and duplicate.json()["idempotent"] is True
        illegal = await rpc.post(f"/internal/orders/return-requests/{first.id}/reject", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "不符合退货政策", "operation_key": "return-reject-a-1"})
        assert illegal.status_code == 409

        rejected = await rpc.post(f"/internal/orders/return-requests/{second.id}/reject", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "不符合退货条件", "operation_key": "return-reject-a-2", "note": "内部备注"})
        assert rejected.status_code == 200
        rejected_body = rejected.json()
        assert rejected_body["status"] == "rejected"
        assert rejected_body["audit"]["decision"] == "rejected"
        assert rejected_body["audit"]["actor_id"] == "actor-a"
        assert rejected_body["audit"]["decided_at"] == rejected_body["updated_at"]
        assert rejected_body["audit"]["decision_reason"] == "不符合退货条件"
        assert rejected_body["audit"]["operation_key"] == "return-reject-a-2"

        repeated_reject = await rpc.post(f"/internal/orders/return-requests/{second.id}/reject", params={"tenant_id": seller_a.id}, json={"actor_id": "actor-a", "decision_reason": "不符合退货条件", "operation_key": "return-reject-a-2"})
        assert repeated_reject.status_code == 200 and repeated_reject.json()["idempotent"] is True

        invalid_filter = await rpc.get("/internal/orders/return-requests", params={"tenant_id": seller_a.id, "status": "not-a-state"})
        assert invalid_filter.status_code == 422

        remaining = await rpc.get("/internal/orders/return-requests", params={"tenant_id": seller_a.id, "status": "requested"})
        assert remaining.status_code == 200
        assert remaining.json()["total"] == 0
        seller_b_rows = await rpc.get("/internal/orders/return-requests", params={"tenant_id": seller_b.id})
        assert seller_b_rows.status_code == 200
        assert [row["id"] for row in seller_b_rows.json()["returns"]] == [other.id]

    persisted = await db_session.scalar(select(ReturnRequest).where(ReturnRequest.id == first.id))
    await db_session.refresh(persisted)
    assert persisted.status == "approved"


async def test_return_decision_reason_is_persisted_and_terminal_retry_is_strict(
        client, db_session):
    seller, _ = await _login(client, db_session, "returns-reason@example.com",
                             "Returns Reason")
    row = await _seed_return(db_session, seller.id, "reason-1")
    await db_session.commit()

    async with await _internal_client() as rpc:
        invalid = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "   "})
        assert invalid.status_code == 422
        too_long = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "x" * 1001})
        assert too_long.status_code == 422

        first = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "不符合退货政策",
                  "operation_key": "erp:return:reason-1:rejected"})
        assert first.status_code == 200
        assert first.json()["decision_reason"] == "不符合退货政策"
        replay = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "不符合退货政策",
                  "operation_key": "erp:return:reason-1:rejected"})
        assert replay.status_code == 200 and replay.json()["idempotent"] is True
        conflict_reason = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "理由被改写",
                  "operation_key": "erp:return:reason-1:rejected"})
        assert conflict_reason.status_code == 409
        conflict_key = await rpc.post(
            f"/internal/orders/return-requests/{row.id}/reject",
            params={"tenant_id": seller.id},
            json={"actor_id": "actor", "decision_reason": "不符合退货政策",
                  "operation_key": "another-key"})
        assert conflict_key.status_code == 409

    persisted = await db_session.get(ReturnRequest, row.id)
    await db_session.refresh(persisted)
    assert persisted.decision_reason == "不符合退货政策"
    assert persisted.decision_operation_key == "erp:return:reason-1:rejected"


async def test_refund_rejection_reason_and_operation_are_idempotent(
        client, db_session):
    seller, _ = await _login(client, db_session, "refund-reason@example.com",
                             "Refund Reason")
    order = Order(tenant_id="buyer-refund-reason", seller_tenant_id=seller.id,
                  user_id="buyer-refund-reason", order_no="REFUND-REASON-1",
                  status="paid", total_cents=2000)
    db_session.add(order)
    await db_session.flush()
    row = RefundRequest(tenant_id=seller.id, user_id=order.user_id,
                        order_id=order.id, reason="商品损坏", status="pending")
    db_session.add(row)
    await db_session.commit()

    async with await _internal_client() as rpc:
        first = await rpc.post(
            f"/internal/orders/refund-requests/{row.id}/decision",
            params={"tenant_id": seller.id},
            json={"status": "rejected", "actor_id": "actor",
                  "decision_reason": "证据不足",
                  "operation_key": "erp:refund:reason-1:rejected"})
        assert first.status_code == 200
        replay = await rpc.post(
            f"/internal/orders/refund-requests/{row.id}/decision",
            params={"tenant_id": seller.id},
            json={"status": "rejected", "actor_id": "actor",
                  "decision_reason": "证据不足",
                  "operation_key": "erp:refund:reason-1:rejected"})
        assert replay.status_code == 200 and replay.json()["idempotent"] is True
        conflict = await rpc.post(
            f"/internal/orders/refund-requests/{row.id}/decision",
            params={"tenant_id": seller.id},
            json={"status": "rejected", "actor_id": "actor",
                  "decision_reason": "改写理由",
                  "operation_key": "erp:refund:reason-1:rejected"})
        assert conflict.status_code == 409

    persisted = await db_session.get(RefundRequest, row.id)
    await db_session.refresh(persisted)
    assert persisted.decision_reason == "证据不足"
    assert persisted.decision_operation_key == "erp:refund:reason-1:rejected"
