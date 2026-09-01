"""ERP CRM（跨境 B2B 客户管理 + Agent 智能）API 测试。

覆盖：总览 / 联系人 CRUD+列表过滤 / 互动时间线 / 任务 / Agent 三个智能点
（AI 网关在测试环境未配置 → 验证优雅降级：端点不报错、ai_enabled=false）。
"""
import pytest

# 注册 CRM 表到 Base.metadata（conftest 的 create_all 才能建出 crm_* 表）
from MAPstore.backend.domain import erp_models  # noqa: F401


async def _register(client, email, tenant):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def test_crm_requires_auth(client):
    assert (await client.get("/v1/erp/crm/contacts")).status_code == 401


async def test_crm_contact_crud_and_filters(client):
    reg, h = await _register(client, "crm1@x.com", "crm1")

    # 初始总览
    r = await client.get("/v1/erp/crm/overview", headers=h)
    assert r.status_code == 200 and r.json()["total_contacts"] == 0

    # 创建两个联系人（不同分群/标签）
    r = await client.post("/v1/erp/crm/contacts", headers=h, json={
        "name": "Alice", "company": "Acme GmbH", "email": "alice@acme.de",
        "country": "DE", "language": "de", "tags": ["vip", "importer"],
        "segment": "vip", "status": "regular"})
    assert r.status_code == 200
    cid = r.json()["contact"]["id"]

    await client.post("/v1/erp/crm/contacts", headers=h, json={
        "name": "Bob", "company": "Bob Co", "email": "bob@bob.us",
        "country": "US", "segment": "lead", "tags": ["lead"]})

    # 列表：总数 2
    r = await client.get("/v1/erp/crm/contacts", headers=h)
    assert r.status_code == 200 and r.json()["total"] == 2

    # 过滤：分群 vip
    r = await client.get("/v1/erp/crm/contacts", headers=h,
                         params={"segment": "vip"})
    assert r.json()["total"] == 1 and r.json()["contacts"][0]["name"] == "Alice"

    # 过滤：标签 importer
    r = await client.get("/v1/erp/crm/contacts", headers=h,
                         params={"tag": "importer"})
    assert r.json()["total"] == 1

    # 过滤：搜索 bob
    r = await client.get("/v1/erp/crm/contacts", headers=h,
                         params={"search": "bob"})
    assert r.json()["total"] == 1

    # 更新
    r = await client.put(f"/v1/erp/crm/contacts/{cid}", headers=h, json={
        "status": "regular", "note": "关键客户"})
    assert r.status_code == 200 and r.json()["contact"]["note"] == "关键客户"

    # 单查
    r = await client.get(f"/v1/erp/crm/contacts/{cid}", headers=h)
    assert r.status_code == 200 and r.json()["contact"]["company"] == "Acme GmbH"

    # 总览：分状态分布 + 流失风险（健康分默认 100，无风险）
    r = await client.get("/v1/erp/crm/overview", headers=h)
    body = r.json()
    assert body["total_contacts"] == 2
    assert body["at_risk"] == 0
    assert body["by_status"].get("regular") == 1


async def test_crm_contact_archive_hides_detail_until_restore(client):
    _, h = await _register(client, "crm-archive@x.com", "crm-archive")
    cid = (await client.post("/v1/erp/crm/contacts", headers=h, json={
        "name": "Archived Contact", "email": "archived@x.com",
    })).json()["contact"]["id"]

    archived = await client.post(
        f"/v1/erp/crm/contacts/{cid}/archive", headers=h)
    assert archived.status_code == 200
    assert archived.json()["contact"]["archived_at"] is not None
    assert (await client.get(
        f"/v1/erp/crm/contacts/{cid}", headers=h)).status_code == 404

    default_list = await client.get("/v1/erp/crm/contacts", headers=h)
    assert default_list.status_code == 200
    assert default_list.json()["total"] == 0
    archived_list = await client.get(
        "/v1/erp/crm/contacts", headers=h,
        params={"include_archived": True})
    assert archived_list.status_code == 200
    assert archived_list.json()["total"] == 1

    restored = await client.post(
        f"/v1/erp/crm/contacts/{cid}/restore", headers=h)
    assert restored.status_code == 200
    assert restored.json()["contact"]["archived_at"] is None
    assert (await client.get(
        f"/v1/erp/crm/contacts/{cid}", headers=h)).status_code == 200


async def test_crm_interaction_timeline_and_tasks(client):
    reg, h = await _register(client, "crm2@x.com", "crm2")
    cid = (await client.post("/v1/erp/crm/contacts", headers=h, json={
        "name": "Carol", "email": "carol@x.com"})).json()["contact"]["id"]

    # 互动
    r = await client.post("/v1/erp/crm/interactions", headers=h, json={
        "contact_id": cid, "channel": "email", "direction": "out",
        "summary": "发送报价单", "sentiment": "positive"})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/crm/contacts/{cid}/timeline", headers=h)
    assert r.status_code == 200 and len(r.json()["interactions"]) == 1

    # 任务：创建 + 列表 + 完成
    r = await client.post("/v1/erp/crm/tasks", headers=h, json={
        "contact_id": cid, "task_type": "call", "priority": "high",
        "due_at": "2026-09-01T10:00:00", "note": "确认复购意向"})
    assert r.status_code == 200
    tid = r.json()["task"]["id"]
    body = (await client.get("/v1/erp/crm/tasks", headers=h,
                             params={"status": "open"})).json()
    assert len(body["tasks"]) == 1
    r = await client.patch(f"/v1/erp/crm/tasks/{tid}", headers=h,
                           json={"done": True})
    assert r.status_code == 200 and r.json()["task"]["done"] is True
    body = (await client.get("/v1/erp/crm/tasks", headers=h,
                             params={"status": "open"})).json()
    assert len(body["tasks"]) == 0

    # 删除联系人级联
    r = await client.delete(f"/v1/erp/crm/contacts/{cid}", headers=h)
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/crm/contacts/{cid}", headers=h)
    assert r.status_code == 404


async def test_crm_agent_endpoints_degrade_gracefully(client):
    """AI 网关未配置 → 三个智能点优雅降级（不报错，ai_enabled=false）。"""
    reg, h = await _register(client, "crm3@x.com", "crm3")
    cid = (await client.post("/v1/erp/crm/contacts", headers=h, json={
        "name": "Dave", "email": "dave@x.com", "country": "FR",
        "language": "fr"})).json()["contact"]["id"]

    r = await client.post(f"/v1/erp/crm/contacts/{cid}/enrich", headers=h,
                          json={"orders_summary": "3 orders, $1200"})
    assert r.status_code == 200
    assert r.json()["ai_enabled"] is False
    # 未富集时原值保留
    assert (await client.get(f"/v1/erp/crm/contacts/{cid}",
                              headers=h)).json()["contact"]["segment"] == ""

    r = await client.post(f"/v1/erp/crm/contacts/{cid}/draft-followup",
                          headers=h, json={"context": "确认样品", "lang": "fr"})
    assert r.status_code == 200
    assert r.json()["ai_enabled"] is False

    r = await client.post(f"/v1/erp/crm/contacts/{cid}/next-action", headers=h)
    assert r.status_code == 200
    assert r.json()["ai_enabled"] is False
