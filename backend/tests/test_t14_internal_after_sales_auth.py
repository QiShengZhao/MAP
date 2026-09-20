"""T14 internal after-sales RPC authentication and replay contracts."""
import time

from httpx import ASGITransport, AsyncClient

from thor_platform.config import settings
from thor.platform.infra.internal_service_auth import build_internal_context_headers
from MAPstore.backend.domain.commerce_order_models import Order, RefundRequest
from MAPstore.services.shop_order.main import app as order_app
from backend.tests.test_after_sales_readiness import _login
from backend.tests.test_shop_order_return_requests import _seed_return


def _headers(method: str, path: str, tenant_id: str, actor_id: str,
             **kwargs) -> dict[str, str]:
    return build_internal_context_headers(
        method=method, path=path, tenant_id=tenant_id,
        operator_id=actor_id, **kwargs)


async def _rpc():
    return AsyncClient(
        transport=ASGITransport(app=order_app), base_url="http://shop-order",
        headers={"x-internal-token": settings.INTERNAL_TOKEN})


async def test_after_sales_claims_bind_tenant_operator_and_reject_replay(
        client, db_session):
    seller_a, _ = await _login(client, db_session, "t14-auth-a@example.com",
                               "T14 Auth A")
    seller_b, _ = await _login(client, db_session, "t14-auth-b@example.com",
                               "T14 Auth B")
    first = await _seed_return(db_session, seller_a.id, "auth-a")
    other = await _seed_return(db_session, seller_b.id, "auth-b")
    await db_session.commit()
    path = f"/internal/orders/return-requests/{first.id}/reject"

    async with await _rpc() as rpc:
        forged_actor = await rpc.post(
            path, params={"tenant_id": seller_a.id},
            headers=_headers("POST", path, seller_a.id, "trusted-operator"),
            json={"actor_id": "forged-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-forged-actor"})
        assert forged_actor.status_code == 403

        forged_tenant = await rpc.post(
            path, params={"tenant_id": seller_b.id},
            headers=_headers("POST", path, seller_a.id, "trusted-operator"),
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-forged-tenant"})
        assert forged_tenant.status_code == 403

        different_service = await rpc.post(
            path, params={"tenant_id": seller_a.id},
            headers=_headers("POST", path, seller_a.id, "trusted-operator",
                             service="shop-support"),
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-different-service"})
        assert different_service.status_code == 403

        expired = await rpc.post(
            path, params={"tenant_id": seller_a.id},
            headers=_headers("POST", path, seller_a.id, "trusted-operator",
                             now=int(time.time()) - 301),
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-expired"})
        assert expired.status_code == 401

        trusted_headers = _headers("POST", path, seller_a.id,
                                   "trusted-operator")
        normal = await rpc.post(
            path, params={"tenant_id": seller_a.id}, headers=trusted_headers,
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-normal"})
        assert normal.status_code == 200
        replay = await rpc.post(
            path, params={"tenant_id": seller_a.id}, headers=trusted_headers,
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-normal"})
        assert replay.status_code == 401

        cross_path = f"/internal/orders/return-requests/{other.id}/reject"
        cross_tenant = await rpc.post(
            cross_path, params={"tenant_id": seller_b.id},
            headers=_headers("POST", cross_path, seller_a.id,
                             "trusted-operator"),
            json={"actor_id": "trusted-operator", "decision_reason": "证据不足",
                  "operation_key": "auth-cross-tenant"})
        assert cross_tenant.status_code == 403


async def test_refund_decision_uses_signed_claim_for_persisted_actor_and_tenant(
        client, db_session):
    seller, _ = await _login(client, db_session, "t14-refund-auth@example.com",
                             "T14 Refund Auth")
    other_seller, _ = await _login(
        client, db_session, "t14-refund-auth-other@example.com",
        "T14 Refund Auth Other")
    order = Order(tenant_id="t14-refund-buyer", seller_tenant_id=seller.id,
                  user_id="t14-refund-user", order_no="T14-REFUND-AUTH",
                  status="paid", total_cents=1000)
    other_order = Order(tenant_id="t14-refund-other-buyer",
                        seller_tenant_id=other_seller.id,
                        user_id="t14-refund-other-user",
                        order_no="T14-REFUND-AUTH-OTHER", status="paid",
                        total_cents=1000)
    db_session.add_all([order, other_order])
    await db_session.flush()
    refund = RefundRequest(tenant_id=seller.id, user_id=order.user_id,
                           order_id=order.id, status="pending",
                           amount_cents=100)
    other_refund = RefundRequest(
        tenant_id=other_seller.id, user_id=other_order.user_id,
        order_id=other_order.id, status="pending", amount_cents=100)
    db_session.add_all([refund, other_refund])
    await db_session.commit()
    path = f"/internal/orders/refund-requests/{refund.id}/decision"

    async with await _rpc() as rpc:
        forged_actor = await rpc.post(
            path, params={"tenant_id": seller.id},
            headers=_headers("POST", path, seller.id, "trusted-refund-operator"),
            json={"status": "rejected", "actor_id": "forged-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-forged-actor"})
        assert forged_actor.status_code == 403

        forged_tenant = await rpc.post(
            path, params={"tenant_id": other_seller.id},
            headers=_headers("POST", path, seller.id, "trusted-refund-operator"),
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-forged-tenant"})
        assert forged_tenant.status_code == 403

        different_service = await rpc.post(
            path, params={"tenant_id": seller.id},
            headers=_headers("POST", path, seller.id, "trusted-refund-operator",
                             service="shop-support"),
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-different-service"})
        assert different_service.status_code == 403

        expired = await rpc.post(
            path, params={"tenant_id": seller.id},
            headers=_headers("POST", path, seller.id, "trusted-refund-operator",
                             now=int(time.time()) - 301),
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-expired"})
        assert expired.status_code == 401

        trusted_headers = _headers(
            "POST", path, seller.id, "trusted-refund-operator")
        normal = await rpc.post(
            path, params={"tenant_id": seller.id}, headers=trusted_headers,
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-normal"})
        assert normal.status_code == 200
        replay = await rpc.post(
            path, params={"tenant_id": seller.id}, headers=trusted_headers,
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-normal"})
        assert replay.status_code == 401

        cross_path = f"/internal/orders/refund-requests/{other_refund.id}/decision"
        cross_tenant = await rpc.post(
            cross_path, params={"tenant_id": other_seller.id},
            headers=_headers("POST", cross_path, seller.id,
                             "trusted-refund-operator"),
            json={"status": "rejected", "actor_id": "trusted-refund-operator",
                  "decision_reason": "证据不足", "operation_key": "refund-cross-tenant"})
        assert cross_tenant.status_code == 403

    persisted = await db_session.get(RefundRequest, refund.id)
    await db_session.refresh(persisted)
    assert persisted.status == "rejected"
    assert persisted.reviewed_by == "trusted-refund-operator"
    assert persisted.tenant_id == seller.id
    other_persisted = await db_session.get(RefundRequest, other_refund.id)
    await db_session.refresh(other_persisted)
    assert other_persisted.status == "pending"


def test_erp_after_sales_body_cannot_supply_identity():
    import pytest
    from pydantic import ValidationError
    from MAPstore.services.shop_erp.api import ShopAfterSalesDecisionIn

    with pytest.raises(ValidationError):
        ShopAfterSalesDecisionIn(decision_reason="证据不足",
                                 actor_id="browser-supplied")
