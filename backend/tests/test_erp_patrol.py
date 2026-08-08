"""采购到货逾期巡逻：确认推导交期 + 逾期升级 Agent 跟进任务。"""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.domain.erp_models import (ErpAgentApproval, ErpAgentRun,
                                   ErpOutboxEvent, ErpPurchaseOrder,
                                   ErpSupplierOffer)
from app.domain.models import Product


async def _register(client, email: str, tenant: str):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register", json={
        **cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def _seed(client, db_session, headers, tid,
                offer_lead_days: int | None = None):
    offer_id = ""
    if offer_lead_days is not None:
        offer = ErpSupplierOffer(
            tenant_id=tid, source_channel="factory",
            external_product_id="patrol-offer", product_id="",
            title="lead offer", unit_cost_cents=1000, landed_cost_cents=1200,
            lead_time_days=offer_lead_days, moq=1, status="active")
        db_session.add(offer)
        await db_session.flush()
        offer_id = offer.id
    p = Product(tenant_id=tid, name="patrol mug", price_cents=1999,
                stock=10, active=True)
    db_session.add(p)
    await db_session.commit()
    body = {"items": [{"product_id": p.id, "qty": 2}]}
    if offer_id:
        body["supplier_offer_id"] = offer_id
    r = await client.post("/v1/erp/purchase/orders", headers=headers, json=body)
    po_id = r.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue",
                      headers=headers)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm",
                      headers=headers)
    return po_id, offer_id


@pytest.mark.asyncio
async def test_confirm_derives_expected_at_from_offer(client, db_session):
    reg, h = await _register(client, "patrol-lead@x.com", "patrol-lead")
    po_id, _ = await _seed(client, db_session, h, reg["tenant_id"], offer_lead_days=12)

    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    assert po.expected_at is not None
    assert (po.expected_at - po.confirmed_at).days in (11, 12)


@pytest.mark.asyncio
async def test_confirm_defaults_lead_time_without_offer(client, db_session):
    reg, h = await _register(client, "patrol-default@x.com", "patrol-default")
    po_id, _ = await _seed(client, db_session, h, reg["tenant_id"])

    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    assert po.expected_at is not None
    assert (po.expected_at - po.confirmed_at).days in (6, 7)


@pytest.mark.asyncio
async def test_patrol_escalates_overdue_po_once(client, db_session):
    from datetime import datetime, timedelta
    reg, h = await _register(client, "patrol-overdue@x.com", "patrol-overdue")
    po_id, _ = await _seed(client, db_session, h, reg["tenant_id"])

    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    po.expected_at = datetime.utcnow() - timedelta(days=2)
    await db_session.commit()

    first = (await client.post("/v1/erp/purchase/patrol", headers=h)).json()
    assert first == {"ok": True, "escalated": 1}

    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == reg["tenant_id"],
        ErpAgentRun.agent_type == "purchase_delivery_escalation"))
    assert run is not None
    assert run.status == "awaiting_approval"
    assert run.idempotency_key == f"purchase-delivery-overdue:{po_id}"
    assert run.output_json["days_late"] == 2
    assert run.plan_json["steps"] == ["purchase.follow_up"]
    assert run.plan_json["approval_action_id"]

    approval = await db_session.scalar(select(ErpAgentApproval).where(
        ErpAgentApproval.run_id == run.id))
    assert approval is not None and approval.status == "pending"

    event = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.event_type == "purchase.delivery_overdue"))
    assert event is not None
    assert event.payload["days_late"] == 2

    second = (await client.post("/v1/erp/purchase/patrol", headers=h)).json()
    assert second == {"ok": True, "escalated": 0}


@pytest.mark.asyncio
async def test_patrol_skips_pending_po(client, db_session):
    reg, h = await _register(client, "patrol-fresh@x.com", "patrol-fresh")
    await _seed(client, db_session, h, reg["tenant_id"])

    body = (await client.post("/v1/erp/purchase/patrol", headers=h)).json()
    assert body == {"ok": True, "escalated": 0}
