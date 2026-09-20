"""Real Order-owned after-sales readiness RPC and ERP consumption tests."""
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import Tenant, User
from MAPstore.backend.domain.commerce_order_models import (
    Order, RefundRequest, ReturnRequest,
)

pytestmark = pytest.mark.asyncio
PATH = "/v1/erp/opening-readiness"


async def _login(client, db, email: str, tenant_name: str):
    credentials = {"email": email, "password": "Str0ng!Passw0rd"}
    registered = await client.post("/v1/auth/register", json={
        **credentials, "tenant_name": tenant_name})
    assert registered.status_code in {200, 201}, registered.text
    user = await db.scalar(select(User).where(User.email == email))
    tenant = await db.get(Tenant, registered.json()["tenant_id"])
    await db.commit()
    logged_in = await client.post("/v1/auth/login", json=credentials)
    return tenant, {"Authorization": f"Bearer {logged_in.json()['access_token']}"}


async def _readiness(client, headers, **params):
    async with AsyncClient(
            transport=ASGITransport(app=__import__("thor.platform.main", fromlist=["app"]).app),
            base_url="http://platform") as http:
        response = await http.get(PATH, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return {item["key"]: item for item in response.json()["items"]}


async def _seed_requests(db, seller: str, prefix: str):
    orders = [
        Order(tenant_id=f"{prefix}-buyer-{status}", seller_tenant_id=seller,
              user_id=f"{prefix}-user-{status}", order_no=f"{prefix}-{status}",
              status="paid", total_cents=1000)
        for status in ("pending", "approved", "rejected")
    ]
    orders.append(Order(tenant_id=f"{prefix}-buyer-order-only",
                        seller_tenant_id=seller,
                        user_id=f"{prefix}-order-only",
                        order_no=f"{prefix}-order-only", status="refunded",
                        total_cents=1000))
    db.add_all(orders)
    await db.flush()
    db.add_all([
        RefundRequest(tenant_id=seller, user_id=order.user_id,
                      order_id=order.id, status=status, amount_cents=100)
        for order, status in zip(orders[:3], ("pending", "approved", "rejected"))
    ])
    db.add_all([
        ReturnRequest(tenant_id=seller, user_id=order.user_id,
                      order_id=order.id, rma_no=f"RMA-{prefix}-{status}",
                      status=status)
        for order, status in zip(orders[:3], ("requested", "approved", "rejected"))
    ])
    await db.commit()


async def test_order_after_sales_rpc_is_authenticated_and_tenant_scoped(
        client, db_session):
    await _seed_requests(db_session, "seller-a", "A")
    await _seed_requests(db_session, "seller-b", "B")
    from MAPstore.services.shop_order.main import app as order_app

    async with AsyncClient(transport=ASGITransport(app=order_app),
                           base_url="http://shop-order") as http:
        forbidden = await http.get(
            "/internal/orders/after-sales-summary",
            params={"tenant_id": "seller-a"},
            headers={"X-Internal-Token": "wrong"})
        assert forbidden.status_code == 403
        response_a = await http.get(
            "/internal/orders/after-sales-summary",
            params={"tenant_id": "seller-a"},
            headers={"X-Internal-Token": settings.INTERNAL_TOKEN})
        response_b = await http.get(
            "/internal/orders/after-sales-summary",
            params={"tenant_id": "seller-b"},
            headers={"X-Internal-Token": settings.INTERNAL_TOKEN})
    assert response_a.status_code == response_b.status_code == 200
    for response in (response_a, response_b):
        body = response.json()
        assert body["pending_total"] == 2
        assert body["refund_requests"]["pending"] == 1
        assert body["refund_requests"]["approved"] == 1
        assert body["refund_requests"]["rejected"] == 1
        assert body["refund_requests"]["total"] == 3
        assert body["return_requests"]["pending"] == 1
        assert body["return_requests"]["approved"] == 1
        assert body["return_requests"]["rejected"] == 1
        assert body["return_requests"]["total"] == 3
        assert body["return_requests"]["by_status"] == {
            "requested": 1, "approved": 1, "rejected": 1}


async def test_readiness_consumes_real_rpc_and_empty_is_ready(
        client, db_session):
    tenant, headers = await _login(
        client, db_session, "after-sales-empty@example.com", "After sales empty")
    empty = (await _readiness(client, headers))["after_sales_tasks"]
    assert empty["status"] == "ready"
    assert empty["evidence"]["pending_total"] == 0
    assert empty["evidence"]["refund_requests"]["total"] == 0
    assert empty["evidence"]["return_requests"]["total"] == 0

    await _seed_requests(db_session, tenant.id, "OWN")
    pending = (await _readiness(client, headers))["after_sales_tasks"]
    assert pending["status"] == "pending"
    assert pending["evidence"]["pending_total"] == 2
    assert pending["evidence"]["refund_requests"]["by_status"] == {
        "pending": 1, "approved": 1, "rejected": 1}
    assert pending["evidence"]["return_requests"]["by_status"] == {
        "requested": 1, "approved": 1, "rejected": 1}
    assert pending["href"] == "/orders?tab=after-sale"


async def test_readiness_keeps_rpc_failure_as_error(client, db_session, monkeypatch):
    _, headers = await _login(
        client, db_session, "after-sales-error@example.com", "After sales error")
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    item = (await _readiness(client, headers))["after_sales_tasks"]
    assert item["status"] == "error"
    assert item["evidence"] is None
