"""客服工单 API：客户/客服边界、跨租户隔离、并发不丢消息、访客报修。

原来只有一条用例，而且从头到尾都用管理员账号——客户与客服的权限差异、
跨租户越权、关单后的路径，一条都没覆盖到。
"""
import asyncio

import pytest
from sqlalchemy import select

from thor.domain.models import User
from MAPstore.backend.domain.support_models import SupportMessage, SupportTicket
from MAPstore.services.shop_support import support_flow as flow


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_agent(client, db_session, email="agent@x.com"):
    """客服 = 平台管理员。"""
    cred, _ = await _register(client, email, "support-desk")
    user = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _open_ticket(client, headers, subject="订单物流咨询", **extra):
    r = await client.post("/v1/support/tickets", headers=headers,
                          json={"subject": subject, "body": "请帮忙查询物流状态",
                                **extra})
    assert r.status_code == 200, r.text
    return r.json()


async def test_ticket_lifecycle_and_status_handover(client, db_session):
    agent = await _make_agent(client, db_session)
    ticket = await _open_ticket(client, agent)
    assert ticket["status"] == flow.OPEN
    assert ticket["messages"][0]["body"] == "请帮忙查询物流状态"
    assert ticket["message_count"] == 1

    replied = await client.post(
        f"/v1/support/tickets/{ticket['id']}/messages",
        headers=agent, json={"body": "已查询，包裹正在运输中"})
    assert replied.status_code == 200
    body = replied.json()
    assert len(body["messages"]) == 2
    # 客服回复后应该轮到客户，否则客服侧待办永远挂着
    assert body["status"] == flow.PENDING_CUSTOMER
    assert body["messages"][1]["author_kind"] == "agent"


async def test_list_does_not_inline_message_bodies(client, db_session):
    """列表接口把每张工单的全部对话都吐出来，管理员一开工单台就是全量导出。"""
    agent = await _make_agent(client, db_session)
    await _open_ticket(client, agent)
    listed = await client.get("/v1/support/tickets", headers=agent)
    assert listed.status_code == 200
    row = listed.json()["tickets"][0]
    assert "messages" not in row
    assert row["message_count"] == 1


async def test_list_is_paginated(client, db_session):
    agent = await _make_agent(client, db_session)
    for i in range(3):
        await _open_ticket(client, agent, subject=f"工单 {i}")
    page = await client.get("/v1/support/tickets?limit=2", headers=agent)
    data = page.json()
    assert data["total"] == 3 and len(data["tickets"]) == 2
    tail = await client.get("/v1/support/tickets?limit=2&offset=2", headers=agent)
    assert len(tail.json()["tickets"]) == 1


async def test_customer_cannot_read_another_users_ticket(client, db_session):
    """越权一律 404——403 等于确认工单号存在。"""
    agent = await _make_agent(client, db_session)
    mine = await _open_ticket(client, agent)
    _, other = await _register(client, "stranger@x.com", "stranger-co")
    r = await client.get(f"/v1/support/tickets/{mine['id']}", headers=other)
    assert r.status_code == 404
    r2 = await client.post(f"/v1/support/tickets/{mine['id']}/messages",
                           headers=other, json={"body": "让我看看"})
    assert r2.status_code == 404


async def test_customer_cannot_resolve_only_agents_can(client, db_session):
    """自助注册的买家是自己租户的 owner，不能因此被当成客服。"""
    _, customer = await _register(client, "buyer@x.com", "buyer-co")
    ticket = await _open_ticket(client, customer)
    r = await client.post(f"/v1/support/tickets/{ticket['id']}/status",
                          headers=customer, json={"status": flow.RESOLVED})
    assert r.status_code == 403


async def test_customer_reply_to_own_ticket_is_not_recorded_as_agent(
        client, db_session):
    """买家回复自己的工单必须记成客户，状态回到「等客服」。"""
    _, customer = await _register(client, "buyer3@x.com", "buyer3-co")
    ticket = await _open_ticket(client, customer)
    r = await client.post(f"/v1/support/tickets/{ticket['id']}/messages",
                          headers=customer, json={"body": "再补充一点"})
    body = r.json()
    assert body["messages"][-1]["author_kind"] == "customer"
    assert body["status"] == flow.OPEN


async def test_tenant_admin_can_work_other_buyers_tickets(client, db_session):
    """ERP 客服由租户 owner/admin 处理本店铺其他买家的工单。"""
    cred, admin = await _register(client, "shop-admin@x.com", "shop-admin")
    admin_user = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    from thor.domain.models import TenantMember
    membership = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == admin_user.id))
    ticket = SupportTicket(
        tenant_id=membership.tenant_id,
        user_id="buyer-in-the-same-shop", subject="订单问题", status=flow.OPEN,
        priority="normal", messages=[])
    db_session.add(ticket)
    await db_session.commit()

    resolved = await client.post(
        f"/v1/support/tickets/{ticket.id}/status", headers=admin,
        json={"status": flow.RESOLVED})
    assert resolved.status_code == 200
    templates = await client.get("/v1/support/templates?locale=en",
                                 headers=admin)
    assert templates.status_code == 200


async def test_platform_agent_sees_buyer_tickets_across_tenants(client,
                                                                db_session):
    """买家各自在自己的租户里；按 auth.tenant_id 过滤的话运营者永远看不到他们。"""
    _, customer = await _register(client, "buyer4@x.com", "buyer4-co")
    ticket = await _open_ticket(client, customer, subject="包裹迟迟未到")

    agent = await _make_agent(client, db_session, email="desk@x.com")
    listed = await client.get("/v1/support/tickets", headers=agent)
    assert ticket["id"] in [t["id"] for t in listed.json()["tickets"]], \
        "平台客服看不到买家工单，这套系统对它声称的用途不通"

    detail = await client.get(f"/v1/support/tickets/{ticket['id']}",
                              headers=agent)
    assert detail.status_code == 200
    replied = await client.post(f"/v1/support/tickets/{ticket['id']}/messages",
                                headers=agent, json={"body": "已催促承运商"})
    assert replied.json()["messages"][-1]["author_kind"] == "agent"
    assert replied.json()["status"] == flow.PENDING_CUSTOMER


async def test_buyer_cannot_see_other_tenants_tickets(client, db_session):
    """跨租户可见性只对平台客服放开，普通买家不能顺着这条路越权。"""
    _, a = await _register(client, "b5@x.com", "b5-co")
    mine = await _open_ticket(client, a)
    _, b = await _register(client, "b6@x.com", "b6-co")
    listed = await client.get("/v1/support/tickets", headers=b)
    assert mine["id"] not in [t["id"] for t in listed.json()["tickets"]]
    assert (await client.get(f"/v1/support/tickets/{mine['id']}",
                             headers=b)).status_code == 404


async def test_closed_ticket_rejects_replies_but_can_be_reopened(client,
                                                                 db_session):
    agent = await _make_agent(client, db_session)
    ticket = await _open_ticket(client, agent)
    closed = await client.post(f"/v1/support/tickets/{ticket['id']}/close",
                               headers=agent)
    assert closed.json()["status"] == flow.CLOSED

    blocked = await client.post(
        f"/v1/support/tickets/{ticket['id']}/messages",
        headers=agent, json={"body": "还想再问一句"})
    assert blocked.status_code == 409

    reopened = await client.post(f"/v1/support/tickets/{ticket['id']}/status",
                                 headers=agent, json={"status": flow.OPEN})
    assert reopened.status_code == 200 and reopened.json()["status"] == flow.OPEN
    ok = await client.post(f"/v1/support/tickets/{ticket['id']}/messages",
                           headers=agent, json={"body": "补充一个问题"})
    assert ok.status_code == 200


async def test_illegal_status_jump_is_rejected(client, db_session):
    agent = await _make_agent(client, db_session)
    ticket = await _open_ticket(client, agent)
    await client.post(f"/v1/support/tickets/{ticket['id']}/close", headers=agent)
    r = await client.post(f"/v1/support/tickets/{ticket['id']}/status",
                          headers=agent, json={"status": flow.RESOLVED})
    assert r.status_code == 409


async def test_cannot_attach_someone_elses_order(client, db_session):
    """工单挂订单不校验归属的话，工单详情会把别人的订单号回显出去。"""
    _, customer = await _register(client, "buyer2@x.com", "buyer2-co")
    r = await client.post("/v1/support/tickets", headers=customer,
                          json={"subject": "查订单", "body": "在哪",
                                "order_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 404


async def test_concurrent_replies_do_not_lose_a_message(client, db_session):
    """对话存 JSON 列时，两条同时到达的回复会互相覆盖，直接丢消息。"""
    agent = await _make_agent(client, db_session)
    ticket = await _open_ticket(client, agent)

    bodies = [f"并发回复 {i}" for i in range(5)]
    await asyncio.gather(*[
        client.post(f"/v1/support/tickets/{ticket['id']}/messages",
                    headers=agent, json={"body": b}) for b in bodies])

    rows = (await db_session.scalars(select(SupportMessage).where(
        SupportMessage.ticket_id == ticket["id"]))).all()
    stored = {m.body for m in rows}
    missing = set(bodies) - stored
    assert not missing, f"并发回复丢了：{sorted(missing)}"


async def test_messages_are_rows_not_a_json_blob(client, db_session):
    agent = await _make_agent(client, db_session)
    ticket = await _open_ticket(client, agent)
    row = await db_session.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket["id"]))
    assert not (row.messages or []), "消息不应再写回 JSON 列"
    n = len((await db_session.scalars(select(SupportMessage).where(
        SupportMessage.ticket_id == ticket["id"]))).all())
    assert n == 1


async def test_unknown_status_filter_is_rejected(client, db_session):
    agent = await _make_agent(client, db_session)
    r = await client.get("/v1/support/tickets?status=whatever", headers=agent)
    assert r.status_code == 400


async def _subjects(client, headers, query=""):
    r = await client.get("/v1/support/tickets?limit=50" + query, headers=headers)
    assert r.status_code == 200, r.text
    return [t["subject"] for t in r.json()["tickets"]]


async def test_priority_sort_puts_urgent_first(client, db_session):
    """工单台的队列序必须在 SQL 里排。

    客服台是分页的，只对当前页做 sort_key 重排会把 urgent 留在第二页。
    """
    agent = await _make_agent(client, db_session)
    await _open_ticket(client, agent, subject="低优先", priority="low")
    await _open_ticket(client, agent, subject="紧急", priority="urgent")
    await _open_ticket(client, agent, subject="普通", priority="normal")

    assert await _subjects(client, agent, "&sort=priority") == [
        "紧急", "普通", "低优先"]
    # 默认仍按最后回复时间，不改变既有调用方的行为
    assert await _subjects(client, agent) == ["普通", "紧急", "低优先"]
    assert await _subjects(client, agent, "&sort=recent") == [
        "普通", "紧急", "低优先"]


async def test_priority_sort_keeps_active_tickets_above_dead_ones(
        client, db_session):
    """优先级由客户自己选，紧急的死单不能压住新问题。"""
    agent = await _make_agent(client, db_session)
    dead = await _open_ticket(client, agent, subject="已解决的紧急单",
                              priority="urgent")
    await _open_ticket(client, agent, subject="新来的低优先", priority="low")

    done = await client.post(f"/v1/support/tickets/{dead['id']}/status",
                             headers=agent, json={"status": flow.RESOLVED})
    assert done.status_code == 200

    assert await _subjects(client, agent, "&sort=priority") == [
        "新来的低优先", "已解决的紧急单"]


async def test_unknown_sort_is_rejected(client, db_session):
    agent = await _make_agent(client, db_session)
    r = await client.get("/v1/support/tickets?sort=whatever", headers=agent)
    assert r.status_code == 422
