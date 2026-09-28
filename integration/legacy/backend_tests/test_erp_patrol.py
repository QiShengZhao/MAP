"""采购到货逾期巡逻：确认推导交期 + 逾期升级 Agent 跟进任务。"""
from datetime import timedelta

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (ErpAgentApproval, ErpAgentRun,
                                   ErpChannelConnection, ErpOutboxEvent,
                                   ErpPurchaseOrder, ErpSupplier,
                                   ErpSupplierFollowUpTask, ErpSupplierOffer)
from MAPstore.backend.domain.catalog_models import Product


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
    assert run.idempotency_key.startswith(
        f"purchase-delivery-overdue:{po_id}:")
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


@pytest.mark.asyncio
async def test_follow_up_approval_completes_run_and_marks_po(client,
                                                             db_session):
    from datetime import datetime, timedelta
    reg, h = await _register(client, "patrol-approve@x.com", "patrol-approve")
    po_id, _ = await _seed(client, db_session, h, reg["tenant_id"])

    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    po.expected_at = datetime.utcnow() - timedelta(days=1)
    await db_session.commit()

    await client.post("/v1/erp/purchase/patrol", headers=h)
    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == reg["tenant_id"],
        ErpAgentRun.agent_type == "purchase_delivery_escalation"))

    r = await client.post(f"/v1/erp/agent/runs/{run.id}/approve", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "completed"

    db_session.expire_all()
    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    assert "[agent] supplier follow-up approved" in po.note
    follow_up_event = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == reg["tenant_id"],
        ErpOutboxEvent.event_type == "purchase.delivery_follow_up.requested"))
    assert follow_up_event is not None
    assert follow_up_event.payload["po_id"] == po_id
    follow_ups = await client.get("/v1/erp/purchase/follow-ups", headers=h)
    assert follow_ups.status_code == 200
    assert follow_ups.json()["tasks"][0]["purchase_order_id"] == po_id
    assert follow_ups.json()["tasks"][0]["status"] == "awaiting_connector"
    connected = await client.put(
        "/v1/erp/channels/connections/manual", headers=h, json={
            "provider": "webhook", "config": {
                "follow_up_url": "https://supplier.example/follow-up"}})
    assert connected.status_code == 200
    follow_ups = await client.get("/v1/erp/purchase/follow-ups", headers=h)
    assert follow_ups.json()["tasks"][0]["status"] == "queued"

    again = (await client.post("/v1/erp/purchase/patrol", headers=h)).json()
    assert again == {"ok": True, "escalated": 1}  # 新任务再次升级（原任务已完成）


@pytest.mark.asyncio
async def test_follow_up_rejection_stops_escalation(client, db_session):
    from datetime import datetime, timedelta
    reg, h = await _register(client, "patrol-reject@x.com", "patrol-reject")
    po_id, _ = await _seed(client, db_session, h, reg["tenant_id"])

    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    po.expected_at = datetime.utcnow() - timedelta(days=1)
    await db_session.commit()

    await client.post("/v1/erp/purchase/patrol", headers=h)
    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == reg["tenant_id"],
        ErpAgentRun.agent_type == "purchase_delivery_escalation"))

    r = await client.post(f"/v1/erp/agent/runs/{run.id}/reject", headers=h,
                          params={"reason": "contacted supplier already"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"


@pytest.mark.asyncio
async def test_supplier_performance_tracks_on_time_receipt(client, db_session):
    from datetime import datetime, timedelta

    reg, h = await _register(client, "patrol-scorecard@x.com", "patrol-scorecard")
    supplier = ErpSupplier(tenant_id=reg["tenant_id"], name="Factory Scorecard")
    product = Product(tenant_id=reg["tenant_id"], name="scorecard mug",
                      price_cents=1999, stock=0, active=True)
    db_session.add_all([supplier, product])
    await db_session.commit()
    supplier_id = supplier.id

    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "supplier_id": supplier.id,
        "expected_at": (datetime.utcnow() + timedelta(days=5)).isoformat(),
        "items": [{"product_id": product.id, "qty": 2}],
    })
    assert created.status_code == 200
    po_id = created.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue", headers=h)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm", headers=h)
    received = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h, json={})
    assert received.status_code == 200

    db_session.expire_all()
    po = await db_session.scalar(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.id == po_id))
    assert po.received_at is not None

    scorecard = await client.get("/v1/erp/purchase/supplier-performance",
                                 headers=h)
    assert scorecard.status_code == 200
    row = scorecard.json()["suppliers"][0]
    assert row["supplier_id"] == supplier_id
    assert row["orders"] == 1
    assert row["received"] == 1
    assert row["on_time"] == 1
    assert row["on_time_rate"] == 1.0
    assert row["avg_lead_time_days"] >= 0


@pytest.mark.asyncio
async def test_supplier_selection_penalizes_late_supplier(db_session):
    from datetime import datetime, timedelta
    from MAPstore.services.shop_erp.api import _best_supplier_offer

    tid = "supplier-selection-tenant"
    product = Product(tenant_id=tid, name="selection mug", active=True)
    late = ErpSupplier(tenant_id=tid, name="Late Factory")
    reliable = ErpSupplier(tenant_id=tid, name="Reliable Factory")
    db_session.add_all([product, late, reliable])
    await db_session.flush()
    late_offer = ErpSupplierOffer(
        tenant_id=tid, supplier_id=late.id, source_channel="factory",
        external_product_id="late-offer", product_id=product.id,
        title="late", landed_cost_cents=1000, unit_cost_cents=1000,
        quality_score=4, status="active")
    reliable_offer = ErpSupplierOffer(
        tenant_id=tid, supplier_id=reliable.id, source_channel="factory",
        external_product_id="reliable-offer", product_id=product.id,
        title="reliable", landed_cost_cents=1000, unit_cost_cents=1000,
        quality_score=4, status="active")
    now = datetime.utcnow()
    late_po = ErpPurchaseOrder(
        tenant_id=tid, po_no="PO-SCORE-LATE", supplier_id=late.id,
        status="received", confirmed_at=now - timedelta(days=12),
        expected_at=now - timedelta(days=5),
        received_at=now - timedelta(days=1))
    db_session.add_all([late_offer, reliable_offer, late_po])
    await db_session.commit()

    offer, _, reason = await _best_supplier_offer(db_session, tid, product.id)

    assert offer.id == reliable_offer.id
    assert "on_time" in reason


@pytest.mark.asyncio
async def test_follow_up_worker_sends_connected_task(db_session):
    from MAPstore.services.shop_erp.supplier_follow_up import process_follow_up_tasks

    tid = "follow-up-worker-tenant"
    connection = ErpChannelConnection(
        tenant_id=tid, channel="1688", provider="webhook",
        status="connected", config_json={
            "follow_up_url": "https://supplier.example/follow-up"})
    task = ErpSupplierFollowUpTask(
        tenant_id=tid, run_id="run-follow-up-1", purchase_order_id="po-1",
        supplier_id="supplier-1", provider="1688", status="queued",
        request_json={"po_id": "po-1", "message": "please confirm ETA"})
    db_session.add_all([connection, task])
    await db_session.commit()
    sent = []

    async def sender(current_task, current_connection):
        sent.append((current_task.id, current_connection.channel))
        return {"accepted": True, "provider": current_connection.channel}

    assert await process_follow_up_tasks(db_session, sender=sender) == 1
    await db_session.refresh(task)
    assert task.status == "succeeded"
    assert task.attempts == 1
    assert task.result_json["accepted"] is True
    assert sent == [(task.id, "1688")]
    event = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.event_type == "purchase.delivery_follow_up.sent"))
    assert event is not None


@pytest.mark.asyncio
async def test_failed_follow_up_can_be_manually_retried(client, db_session):
    reg, h = await _register(client, "follow-up-retry@x.com", "follow-up-retry")
    task = ErpSupplierFollowUpTask(
        tenant_id=reg["tenant_id"], run_id="run-retry-1",
        purchase_order_id="po-retry", provider="1688", status="failed",
        attempts=5, max_attempts=5, last_error="provider timeout",
        request_json={"po_id": "po-retry"})
    db_session.add(task)
    await db_session.commit()

    response = await client.post(
        f"/v1/erp/purchase/follow-ups/{task.id}/retry", headers=h)
    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    await db_session.refresh(task)
    assert task.attempts == 0
    assert task.last_error == ""
