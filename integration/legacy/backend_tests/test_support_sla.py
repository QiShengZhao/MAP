"""#46：跨境客服基线 —— SLA 时限、买家时区、话术模板、工单分派。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from thor.domain.models import User
from MAPstore.backend.domain.support_models import SupportReplyTemplate, SupportTicket
from MAPstore.services.shop_support import support_flow as flow


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_agent(client, db_session, email="sla-agent@x.com"):
    cred, _ = await _register(client, email, "sla-desk")
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}, user


def test_sla_due_defaults_by_priority():
    created = datetime(2026, 8, 7, 12, 0, 0)
    due = flow.sla_due_at(created, "normal")
    assert due == created + timedelta(hours=24)
    assert flow.sla_due_at(created, "urgent") == created + timedelta(hours=4)
    assert flow.sla_hours("high") == 12


@pytest.mark.asyncio
async def test_create_ticket_sets_sla_and_timezone(client, db_session):
    agent, _ = await _make_agent(client, db_session)
    r = await client.post("/v1/support/tickets", headers=agent, json={
        "subject": "Invoice / VAT question",
        "body": "Need VAT invoice for order",
        "timezone": "Asia/Tokyo",
        "priority": "high",
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["timezone"] == "Asia/Tokyo"
    assert data["sla_due_at"]
    assert data["first_reply_at"] is None
    assert data["assignee_id"] in (None, "")
    assert data["sla_breached"] is False
    # high = 12h
    created = datetime.fromisoformat(data["created_at"])
    due = datetime.fromisoformat(data["sla_due_at"])
    assert due - created == timedelta(hours=12)


@pytest.mark.asyncio
async def test_agent_first_reply_marks_first_reply_at(client, db_session):
    agent, _ = await _make_agent(client, db_session, "sla-agent2@x.com")
    _, buyer_h = await _register(client, "buyer-sla@x.com", "buyer-sla")
    ticket = (await client.post("/v1/support/tickets", headers=buyer_h, json={
        "subject": "Where is my package",
        "body": "Tracking stuck",
        "timezone": "Europe/Berlin",
    })).json()
    assert ticket["first_reply_at"] is None

    replied = await client.post(
        f"/v1/support/tickets/{ticket['id']}/messages",
        headers=agent, json={"body": "Your parcel left the hub yesterday."})
    assert replied.status_code == 200, replied.text
    body = replied.json()
    assert body["first_reply_at"] is not None
    # 二次回复不改首响时间
    first = body["first_reply_at"]
    again = await client.post(
        f"/v1/support/tickets/{ticket['id']}/messages",
        headers=agent, json={"body": "ETA tomorrow."})
    assert again.json()["first_reply_at"] == first


@pytest.mark.asyncio
async def test_assign_ticket_to_agent(client, db_session):
    agent, agent_user = await _make_agent(client, db_session, "sla-agent3@x.com")
    ticket = (await client.post("/v1/support/tickets", headers=agent, json={
        "subject": "Assign me", "body": "please",
    })).json()
    r = await client.post(
        f"/v1/support/tickets/{ticket['id']}/assign",
        headers=agent, json={"assignee_id": agent_user.id})
    assert r.status_code == 200, r.text
    assert r.json()["assignee_id"] == agent_user.id


@pytest.mark.asyncio
async def test_reply_templates_seeded_and_filterable(client, db_session):
    agent, _ = await _make_agent(client, db_session, "tpl-agent@x.com")
    r = await client.get("/v1/support/templates?locale=en&category=invoice",
                         headers=agent)
    assert r.status_code == 200, r.text
    items = r.json()["templates"]
    assert items, "应有发票类英文话术种子"
    assert all(t["locale"] == "en" and t["category"] == "invoice" for t in items)
    assert all(t["title"] and t["body"] for t in items)


@pytest.mark.asyncio
async def test_sla_breach_scanner_marks_overdue(client, db_session):
    from integration.commerce.legacy_commerce_jobs import scan_support_sla_breaches

    agent, _ = await _make_agent(client, db_session, "breach-agent@x.com")
    ticket = (await client.post("/v1/support/tickets", headers=agent, json={
        "subject": "Overdue", "body": "help", "priority": "urgent",
    })).json()
    row = await db_session.get(SupportTicket, ticket["id"])
    row.sla_due_at = datetime.utcnow() - timedelta(hours=1)
    row.first_reply_at = None
    await db_session.commit()

    n = await scan_support_sla_breaches()
    assert n >= 1
    await db_session.refresh(row)
    assert row.sla_breached is True
