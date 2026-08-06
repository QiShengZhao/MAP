async def test_support_ticket_lifecycle(client, db_session):
    from test_shop import _make_admin

    headers = await _make_admin(client, db_session)
    created = await client.post(
        "/v1/support/tickets",
        headers=headers,
        json={"subject": "订单物流咨询", "body": "请帮忙查询物流状态"},
    )
    assert created.status_code == 200
    ticket = created.json()
    assert ticket["status"] == "open"
    assert ticket["messages"][0]["body"] == "请帮忙查询物流状态"

    listed = await client.get("/v1/support/tickets", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["tickets"][0]["id"] == ticket["id"]

    replied = await client.post(
        f"/v1/support/tickets/{ticket['id']}/messages",
        headers=headers,
        json={"body": "已查询，包裹正在运输中"},
    )
    assert replied.status_code == 200
    assert len(replied.json()["messages"]) == 2
