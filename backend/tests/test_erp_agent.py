from MAPstore.services.shop_erp.source_adapters import get_source_adapter
from MAPstore.services.shop_erp.agent_tools import safe_plan
from MAPstore.services.shop_erp.agent_executor import execute_tool
from MAPstore.services.shop_erp.agent_dispatch import dispatch_event


def test_1688_adapter_normalizes_supplier_fields():
    out = get_source_adapter("1688").normalize({
        "offerId": "offer-1", "sellerId": "seller-1",
        "subject": "USB Hub", "price": "12.50",
        "skus": [{"sku": "black"}],
    })
    assert out["external_product_id"] == "offer-1"
    assert out["seller_id"] == "seller-1"
    assert out["title"] == "USB Hub"
    assert out["price_cents"] == 1250
    assert out["variants"][0]["sku"] == "black"


def test_canonical_cents_are_not_scaled_twice():
    out = get_source_adapter("alibaba").normalize({
        "productId": "p1", "title": "Cable", "price_cents": 2999,
        "supplier_cost_cents": 900,
    })
    assert out["price_cents"] == 2999
    assert out["supplier_cost_cents"] == 900


def test_agent_plan_cannot_invent_tools_or_skip_publish_approval():
    plan = safe_plan({"steps": ["drop_database", "pricing.calculate"],
                      "risk": "low"})
    assert "drop_database" not in plan["steps"]
    assert "pricing.calculate" in plan["steps"]
    assert "listing.publish" in plan["steps"]


# ---------- 采购执行 Agent 闭环 ----------
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (ErpAgentAction, ErpAgentRun,
                                   ErpOutboxEvent)


async def _po_register(client, db_session, email="po-agent@x.com",
                       tenant="po-agent"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register", json={
        **cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def _dispatch_pending(db_session, tid):
    """模拟 outbox worker：把本事务未发布事件逐条派发。"""
    from datetime import datetime
    events = (await db_session.scalars(select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == tid,
        ErpOutboxEvent.status == "pending"))).all()
    for e in events:
        run_id = await dispatch_event(db_session, e)
        if run_id:
            e.payload = {**(e.payload or {}), "agent_run_id": run_id}
        e.status = "published"
        e.published_at = datetime.utcnow()
    await db_session.commit()
    return events


async def _seed_product(client, db_session, tid):
    from MAPstore.backend.domain.catalog_models import Product
    p = Product(tenant_id=tid, name="PO Agent Mug", price_cents=1999,
                stock=10, safety_stock=3, active=True)
    db_session.add(p)
    await db_session.commit()
    return p.id


@pytest.mark.asyncio
async def test_purchase_lifecycle_drives_agent_tracking_run(client,
                                                            db_session):
    reg, h = await _po_register(client, db_session)
    tid = reg["tenant_id"]
    pid = await _seed_product(client, db_session, tid)

    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": pid, "qty": 3}]})
    assert r.status_code == 200
    po_id = r.json()["id"]

    assert (await client.post(f"/v1/erp/purchase/orders/{po_id}/issue",
                              headers=h)).json()["status"] == "issued"
    assert (await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm",
                              headers=h)).json()["supplier_status"] == "confirmed"
    assert (await client.post(f"/v1/erp/purchase/orders/{po_id}/receive",
                              headers=h, json={})).json()["status"] == "received"

    await _dispatch_pending(db_session, tid)

    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == tid,
        ErpAgentRun.agent_type == "purchase_order_monitor"))
    assert run is not None
    assert run.idempotency_key == f"purchase-order-track:{po_id}"
    milestones = [m["event"] for m in run.output_json["milestones"]]
    assert milestones == ["issued", "confirmed", "received"]
    assert run.status == "completed"
    assert run.completed_at is not None

    actions = (await db_session.scalars(select(ErpAgentAction).where(
        ErpAgentAction.run_id == run.id))).all()
    assert len(actions) == 3
    assert {a.tool_name for a in actions} == {"purchase.track"}
    assert all(a.status == "succeeded" for a in actions)


@pytest.mark.asyncio
async def test_purchase_cancel_marks_tracking_run_completed(client,
                                                            db_session):
    reg, h = await _po_register(client, db_session, email="po-cancel@x.com",
                                tenant="po-cancel")
    tid = reg["tenant_id"]
    pid = await _seed_product(client, db_session, tid)

    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": pid, "qty": 2}]})
    po_id = r.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue", headers=h)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/cancel", headers=h)

    await _dispatch_pending(db_session, tid)

    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == tid,
        ErpAgentRun.agent_type == "purchase_order_monitor"))
    assert run is not None
    milestones = [m["event"] for m in run.output_json["milestones"]]
    assert milestones == ["issued", "cancelled"]
    assert run.status == "completed"
