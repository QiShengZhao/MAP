"""渠道连接器框架 + AI 铺货分发（人工审批闸）测试。

覆盖：
- get_connector 注册表：self→SelfConnector，1688→Ali1688SupplyConnector，未知→Stub
- SelfConnector 双向打通：publish_product 上架+本地化、pull_orders 订单回流、sync_inventory 一致性
- Ali1688SupplyConnector：fetch_offers 桩目录；ingest_offers → AI 选品入库（awaiting_approval）
- /channels/connections/self/sync 真正分发（库存核对+订单回流）
- /v1/erp/distribution/run 生成待审批分发任务；/agent/runs/{id}/approve 后商品上架
- /channels/connections/1688/sync 供货源拉取 → AI 选品入库
"""
import urllib.error

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain import erp_models  # noqa: F401 注册 erp_* 表（含 erp_outbox_events）
from MAPstore.services.shop_erp.connectors import (
    get_connector, channel_kind, SelfConnector, Ali1688SupplyConnector,
    StubConnector, AmazonConnector, TemuConnector, TikTokConnector,
    _sign_alibaba, _sign_temu, _sign_tiktok,
)
from MAPstore.services.shop_erp.source_adapters import get_source_adapter
from MAPstore.services.shop_erp.agent_runtime import start_source_import
from app.infra.service_client import CatalogClient

pytestmark = pytest.mark.asyncio


class _Auth:
    def __init__(self, tid, uid="u1"):
        self.tenant_id = tid
        self.user_id = uid


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register",
                             json={**cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def test_get_connector_registry():
    assert isinstance(get_connector("self"), SelfConnector)
    assert isinstance(get_connector("1688"), Ali1688SupplyConnector)
    assert isinstance(get_connector("alibaba"), Ali1688SupplyConnector)
    assert isinstance(get_connector("unknown-x"), StubConnector)
    assert channel_kind("self") == "self"
    assert channel_kind("1688") == "supply"
    assert channel_kind("amazon") == "external"


async def test_self_connector_publish_and_pull(client, db_session):
    # Connector reads/writes cross the real Catalog/Order ASGI owner mesh.
    # ``db_session`` is only used to seed and verify owner rows.
    auth = _Auth("t_self")
    p = Product(tenant_id="t_self", name="Test SKU", price_cents=1990,
                stock=10, category_id="c1", active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    sc = SelfConnector()
    r = await sc.publish_product(db=db_session, auth=auth, product_id=p.id,
                                  langs=["en", "ja"])
    assert r.success and r.data["active"] is True
    await db_session.refresh(p)
    assert p.active is True
    assert p.names.get("en") == "Test SKU"  # AI 关闭时回退商品名

    o = Order(tenant_id="t_self", user_id="u1", order_no="O-SYNC-1",
              status="paid", total_cents=1990)
    db_session.add(o)
    await db_session.commit()
    ro = await sc.pull_orders(db=db_session, auth=auth)
    assert ro.success and ro.data["count"] == 1

    # 库存一致性：下架后 sync_inventory 应把 listing 状态对齐
    p.active = False
    await db_session.commit()
    inv = await sc.sync_inventory(db=db_session, auth=auth)
    assert inv.data["checked"] == 1
    assert inv.success and inv.data["synced"] >= 1


async def test_1688_supply_connector_fetch_and_ingest(client, db_session):
    # Source import persists product drafts through the Catalog owner RPC.
    auth = _Auth("t_supply")
    c = Ali1688SupplyConnector(channel="1688")
    f = await c.fetch_offers(db=db_session, auth=auth, limit=20)
    assert f.success and f.data["stub"] is True
    offers = f.data["offers"]
    assert len(offers) == 12  # 确定性 stub 目录：12 个差异化品类

    ing = await c.ingest_offers(db=db_session, auth=auth, limit=20)
    assert ing.success
    assert ing.data["count"] == 12
    runs = (await db_session.scalars(select(erp_models.ErpAgentRun).where(
        erp_models.ErpAgentRun.tenant_id == "t_supply",
        erp_models.ErpAgentRun.agent_type == "source_import"))).all()
    assert len(runs) == 12
    assert all(r.status == "awaiting_approval" for r in runs)


async def test_source_import_catalog_draft_compensates_failed_erp_commit(
        client, db_session, monkeypatch):
    """A split Catalog commit is undone when the ERP transaction cannot commit.

    The retry reuses the same stable operation identity and can create exactly
    one fresh draft because compensation removes Catalog's operation record.
    """
    auth = _Auth("t_supply_compensate")
    connector = Ali1688SupplyConnector(channel="1688")
    payload = (await connector.fetch_offers(
        db=db_session, auth=auth, limit=1)).data["offers"][0]

    real_commit = db_session.commit
    failed = False

    async def fail_once():
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("forced ERP commit failure")
        return await real_commit()

    monkeypatch.setattr(db_session, "commit", fail_once)
    with pytest.raises(RuntimeError, match="forced ERP commit failure"):
        await start_source_import(db_session, auth, payload)

    # The second attempt is not trapped behind a stale Catalog operation ref
    # and produces one ERP-visible product/snapshot.
    result = await start_source_import(db_session, auth, payload)
    assert result["status"] == "awaiting_approval"
    products = await CatalogClient().tenant_products(
        auth.tenant_id, limit=20, db=db_session)
    assert [row["id"] for row in products] == [result["product_id"]]


async def test_catalog_draft_operation_id_is_owner_side_idempotent(
        client, db_session):
    catalog = CatalogClient()
    operation_id = "source-product:" + "a" * 64
    kwargs = {
        "tenant_id": "t_supply_catalog_idem",
        "payload": {"name": "Stable supplier draft", "price_cents": 1000},
        "operation_id": operation_id,
        "db": db_session,
    }
    first = await catalog.upsert_product_draft(**kwargs)
    replay = await catalog.upsert_product_draft(**kwargs)
    assert first["product"]["id"] == replay["product"]["id"]
    assert replay["deduplicated"] is True
    assert replay["operation"] == "created"


async def test_self_sync_and_distribution_approval(client, db_session):
    reg, h = await _register(client, "chan@x.com", "chan-1")
    tid = reg["tenant_id"]
    p = Product(tenant_id=tid, name="Dist SKU", price_cents=2990, stock=5,
                category_id="c1", active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    # self 渠道同步：库存核对 + 订单回流（应成功，不报错）
    rs = await client.post("/v1/erp/channels/connections/self/sync", headers=h)
    assert rs.status_code == 200, rs.text
    body = rs.json()
    assert body["ok"] is True
    assert body["status"] == "connected" and body["kind"] == "self"
    assert "inventory" in body["result"] and "orders" in body["result"]
    assert body["result"]["inventory"]["checked"] >= 1

    # AI 分发：仅未上架 → 生成 1 件待审批任务（全自治 + 审批闸）
    rd = await client.post("/v1/erp/distribution/run", headers=h,
                           json={"channel": "self", "langs": ["en"],
                                 "only_inactive": True})
    assert rd.status_code == 200, rd.text
    run_id = rd.json()["run_id"]
    assert rd.json()["items"] == 1

    # 人工审批 → 商品上架（打通自有 shop）
    ra = await client.post(f"/v1/erp/agent/runs/{run_id}/approve", headers=h)
    assert ra.status_code == 200, ra.text
    await db_session.refresh(p)
    assert p.active is True

    # 供货源 1688 同步：拉取 → AI 选品入库（生成 awaiting_approval 任务）
    r1688 = await client.post("/v1/erp/channels/connections/1688/sync",
                              headers=h)
    assert r1688.status_code == 200, r1688.text
    assert r1688.json()["kind"] == "supply"
    assert (r1688.json()["result"].get("count") or 0) >= 1


async def test_self_sync_reports_order_owner_outage(client, monkeypatch):
    """Owner RPC outages must not be reported as a connected self channel."""
    from app.config import settings

    _, headers = await _register(client, "chan-owner-down@x.com",
                                 "chan-owner-down")
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    response = await client.post(
        "/v1/erp/channels/connections/self/sync", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["status"] == "error"
    assert "orders" in body["result"]["errors"]
    assert body["result"]["orders"] == {}


async def test_unconfigured_and_unknown_syncs_fail_closed(client, monkeypatch):
    """A failed provider/unknown channel is never reported as connected."""
    from app.config import settings

    _, headers = await _register(client, "chan-fail-closed@x.com",
                                 "chan-fail-closed")
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SUPPLY_1688_APP_KEY", "")
    monkeypatch.setattr(settings, "SUPPLY_1688_API_SECRET", "")

    supply = await client.post(
        "/v1/erp/channels/connections/1688/sync", headers=headers)
    assert supply.status_code == 200, supply.text
    assert supply.json()["ok"] is False
    assert supply.json()["status"] == "error"
    assert supply.json()["result"]["error"]

    unknown = await client.post(
        "/v1/erp/channels/connections/not-a-provider/sync", headers=headers)
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["ok"] is False
    assert unknown.json()["status"] == "error"


# ---------------------------------------------------------------------------
# 外部销售平台连接器（Amazon / Temu / TikTok）+ 1688 真实抓取
# ---------------------------------------------------------------------------
def test_sign_helpers_deterministic():
    params = {"app_key": "k", "timestamp": "1", "access_token": "t", "type": "x"}
    s1 = _sign_temu(dict(params), "secret")
    s2 = _sign_temu(dict(params), "secret")
    assert s1 == s2 and len(s1) == 32 and s1.isupper()
    # TikTok 用 SHA256（64 位），且与 Temu 不同
    tk = _sign_tiktok(dict(params), "secret")
    assert len(tk) == 64 and tk != s1
    # 1688 也是 MD5 大写
    assert _sign_alibaba(dict(params), "secret") == s1


async def test_1688_real_fetch_normalize(monkeypatch, db_session):
    """凭据齐全时走真实分支：_http_json 被替换为桩返回，offer 经 _1688Adapter 归一。"""
    from app.config import settings
    monkeypatch.setattr(settings, "SUPPLY_1688_APP_KEY", "appkey")
    monkeypatch.setattr(settings, "SUPPLY_1688_API_SECRET", "appsecret")
    calls = []

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        calls.append((url, data))
        return {"alibaba_product_search_response": {
            "result_to_return": {"offeringArray": [
                {"id": "111", "subject": "Real Offer A", "detail": "d",
                 "price": "12.5", "moq": "10", "sellerId": "s-1",
                 "image": "http://img/a.jpg",
                 "skuArray": [{"sku": "SKU-A", "price": "12.5", "stock": 0}]}]}}}

    c = Ali1688SupplyConnector(channel="1688")
    monkeypatch.setattr(c, "_http_json", fake_http)
    auth = _Auth("t_1688real")
    res = await c.fetch_offers(db=db_session, auth=auth, limit=20)
    assert res.success and res.data["stub"] is False
    offers = res.data["offers"]
    assert len(offers) == 1
    assert offers[0]["external_product_id"] == "111"
    assert offers[0]["source_channel"] == "1688"
    assert offers[0]["price_cents"] == 1250  # 12.5 -> 1250
    # 真实请求应带 MD5 签名（校验时排除 sign 自身）
    sent = calls[0][1]
    signed = {k: v for k, v in sent.items() if k != "sign"}
    assert sent["sign"] == _sign_alibaba(signed, "appsecret")


async def test_external_connectors_registry(monkeypatch):
    assert isinstance(get_connector("amazon"), AmazonConnector)
    assert isinstance(get_connector("temu"), TemuConnector)
    assert isinstance(get_connector("tiktok"), TikTokConnector)
    for ch in ("amazon", "temu", "tiktok"):
        assert channel_kind(ch) == "external"


async def test_external_connector_not_configured(monkeypatch, db_session):
    """未配置凭据 → 安全桩：返回 success=False + 明确未配置原因，不触网。"""
    from app.config import settings
    for k in ("AMAZON_CLIENT_ID", "AMAZON_CLIENT_SECRET",
              "AMAZON_REFRESH_TOKEN", "AMAZON_MARKETPLACE_ID",
              "TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN",
              "TIKTOK_SHOP_APP_KEY", "TIKTOK_SHOP_APP_SECRET",
              "TIKTOK_SHOP_ACCESS_TOKEN"):
        monkeypatch.setattr(settings, k, "")
    auth = _Auth("t_ext")
    for ch in ("amazon", "temu", "tiktok"):
        conn = get_connector(ch)
        assert conn.enabled is False
        p = await conn.publish_product(db=db_session, auth=auth,
                                       product_id="p1", channel=ch)
        assert p.success is False and "未配置凭据" in p.error
        o = await conn.pull_orders(db=db_session, auth=auth)
        assert o.success is False
        inv = await conn.sync_inventory(db=db_session, auth=auth)
        assert inv.success is False


async def test_amazon_publish_and_sync(client, monkeypatch, db_session):
    from app.config import settings
    monkeypatch.setattr(settings, "AMAZON_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "AMAZON_CLIENT_SECRET", "csec")
    monkeypatch.setattr(settings, "AMAZON_REFRESH_TOKEN", "rtok")
    monkeypatch.setattr(settings, "AMAZON_MARKETPLACE_ID", "ATVPDKIKX0DER")

    calls = []

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        calls.append((method, url, json_body, headers))
        if "api.amazon.com/auth/o2/token" in url:
            return {"access_token": "FAKE_LWA"}
        if "/listings/2021-08-01/items/" in url:
            return {"sku": "REMOTE-SKU"}
        return {}

    conn = AmazonConnector()
    monkeypatch.setattr(conn, "_http_json", fake_http)
    auth = _Auth("t_amz")
    p = Product(tenant_id="t_amz", name="Amazon SKU", price_cents=2990,
                stock=7, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    r = await conn.publish_product(db=db_session, auth=auth, product_id=p.id,
                                   channel="amazon")
    assert r.success and r.data["external_id"] == "REMOTE-SKU"
    # LWA 换 token + PUT listing 都被调用，且带 x-amz-access-token 头
    assert any("api.amazon.com/auth/o2/token" in u for _, u, _, _ in calls)
    put = [c for c in calls if "/listings/2021-08-01/items/" in c[1]]
    assert put and put[0][3].get("x-amz-access-token") == "FAKE_LWA"
    # listing 落库
    listing = await db_session.scalar(select(erp_models.ErpChannelListing).where(
        erp_models.ErpChannelListing.tenant_id == "t_amz",
        erp_models.ErpChannelListing.product_id == p.id,
        erp_models.ErpChannelListing.channel == "amazon"))
    assert listing and listing.status == "published" and listing.external_id == "REMOTE-SKU"

    inv = await conn.sync_inventory(db=db_session, auth=auth, product_id=p.id)
    assert inv.success and inv.data["count"] == 1


async def test_temu_publish_signs_request(client, monkeypatch, db_session):
    from app.config import settings
    monkeypatch.setattr(settings, "TEMU_APP_KEY", "ak")
    monkeypatch.setattr(settings, "TEMU_APP_SECRET", "as")
    monkeypatch.setattr(settings, "TEMU_ACCESS_TOKEN", "atok")
    calls = []

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        calls.append(json_body)
        return {"result": {"goods_id": "G123"}}

    conn = TemuConnector()
    monkeypatch.setattr(conn, "_http_json", fake_http)
    auth = _Auth("t_temu")
    p = Product(tenant_id="t_temu", name="Temu SKU", price_cents=1990,
                stock=3, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)
    r = await conn.publish_product(db=db_session, auth=auth, product_id=p.id,
                                   channel="temu")
    assert r.success and r.data["external_id"] == "G123"
    replay = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="temu")
    assert replay.success and replay.data["deduplicated"] is True
    assert len(calls) == 1
    sent = calls[0]
    assert sent["sign"] == _sign_temu(sent, "as")
    assert sent["type"] == "bg.product.create"


async def test_tiktok_publish_signs_request(client, monkeypatch, db_session):
    from app.config import settings
    monkeypatch.setattr(settings, "TIKTOK_SHOP_APP_KEY", "tk")
    monkeypatch.setattr(settings, "TIKTOK_SHOP_APP_SECRET", "ts")
    monkeypatch.setattr(settings, "TIKTOK_SHOP_ACCESS_TOKEN", "ttok")
    monkeypatch.setattr(settings, "TIKTOK_SHOP_SHOP_ID", "SHOP1")
    calls = []

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        calls.append((url, params))
        return {"data": {"product_id": "P999"}}

    conn = TikTokConnector()
    monkeypatch.setattr(conn, "_http_json", fake_http)
    auth = _Auth("t_tk")
    p = Product(tenant_id="t_tk", name="TikTok SKU", price_cents=1590,
                stock=4, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)
    r = await conn.publish_product(db=db_session, auth=auth, product_id=p.id,
                                   channel="tiktok")
    assert r.success and r.data["external_id"] == "P999"
    replay = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="tiktok")
    assert replay.success and replay.data["deduplicated"] is True
    assert len(calls) == 1
    url, sent = calls[0]
    assert "product/create" in url
    assert sent["sign"] == _sign_tiktok(sent, "ts")
    assert sent["shop_id"] == "SHOP1"
    assert sent["idempotency_key"] == r.data["operation_id"]


async def test_temu_explicit_failure_is_durably_retryable(
        client, monkeypatch, db_session):
    """A definite Temu rejection releases the durable gate for a safe retry."""
    from app.config import settings
    monkeypatch.setattr(settings, "TEMU_APP_KEY", "ak")
    monkeypatch.setattr(settings, "TEMU_APP_SECRET", "as")
    monkeypatch.setattr(settings, "TEMU_ACCESS_TOKEN", "atok")
    calls = 0

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"error_code": 40001, "error_msg": "definite rejection"}
        return {"result": {"goods_id": "G-RETRY"}}

    conn = TemuConnector()
    monkeypatch.setattr(conn, "_http_json", fake_http)
    auth = _Auth("t_temu_retry")
    p = Product(tenant_id=auth.tenant_id, name="Temu Retry",
                price_cents=1990, stock=3, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    first = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="temu")
    assert first.success is False
    retry = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="temu")
    assert retry.success is True and retry.data["external_id"] == "G-RETRY"
    assert calls == 2


async def test_temu_ambiguous_network_failure_blocks_duplicate_create(
        client, monkeypatch, db_session):
    """Without provider idempotency, an unknown result fails closed."""
    from app.config import settings
    monkeypatch.setattr(settings, "TEMU_APP_KEY", "ak")
    monkeypatch.setattr(settings, "TEMU_APP_SECRET", "as")
    monkeypatch.setattr(settings, "TEMU_ACCESS_TOKEN", "atok")
    calls = 0

    async def fake_http(method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        nonlocal calls
        calls += 1
        raise urllib.error.URLError("response lost")

    conn = TemuConnector()
    monkeypatch.setattr(conn, "_http_json", fake_http)
    auth = _Auth("t_temu_ambiguous")
    p = Product(tenant_id=auth.tenant_id, name="Temu Ambiguous",
                price_cents=1990, stock=3, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    first = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="temu")
    assert first.success is False
    replay = await conn.publish_product(
        db=db_session, auth=auth, product_id=p.id, channel="temu")
    assert replay.success is False and "reconciliation required" in replay.error
    assert calls == 1


async def test_distribution_to_amazon_end_to_end(client, db_session, monkeypatch):
    """分发到外部平台（Amazon，已配置）→ 审批 → 经连接器真实刊登。"""
    from app.config import settings
    monkeypatch.setattr(settings, "AMAZON_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "AMAZON_CLIENT_SECRET", "csec")
    monkeypatch.setattr(settings, "AMAZON_REFRESH_TOKEN", "rtok")
    monkeypatch.setattr(settings, "AMAZON_MARKETPLACE_ID", "ATVPDKIKX0DER")
    calls = []

    async def fake_http(self, method, url, *, params=None, json_body=None,
                        data=None, headers=None):
        calls.append((url, json_body, headers))
        if "api.amazon.com/auth/o2/token" in url:
            return {"access_token": "FAKE"}
        if "/listings/2021-08-01/items/" in url:
            return {"sku": "REMOTE-SKU"}
        return {}

    monkeypatch.setattr(AmazonConnector, "_http_json", fake_http)
    reg, h = await _register(client, "dist-amz@x.com", "dist-amz")
    tid = reg["tenant_id"]
    p = Product(tenant_id=tid, name="Dist Amazon", price_cents=1990,
                stock=2, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    rd = await client.post("/v1/erp/distribution/run", headers=h,
                           json={"channel": "amazon", "langs": ["en"],
                                 "only_inactive": True})
    assert rd.status_code == 200, rd.text
    run_id = rd.json()["run_id"]
    assert rd.json()["items"] == 1

    ra = await client.post(f"/v1/erp/agent/runs/{run_id}/approve", headers=h)
    assert ra.status_code == 200, ra.text
    body = ra.json()
    assert body["status"] == "completed"
    assert body["output"]["published"] == [p.id]
    # Amazon listing 请求确实发出（带 LWA token）
    assert any("/listings/2021-08-01/items/" in u for u, _, _ in calls)
    assert any(hd and hd.get("x-amz-access-token") == "FAKE" for _, _, hd in calls)


async def test_distribution_approval_surfaces_failures(client, db_session):
    """分发审批：部分渠道发布失败 → run 标记 failed 且失败明细可见。"""
    from MAPstore.backend.domain.catalog_models import Product

    reg, h = await _register(client, "dist-fail@x.com", "dist-fail")
    tid = reg["tenant_id"]
    p = Product(tenant_id=tid, name="Fail SKU", price_cents=1990, stock=5,
                category_id="c1", active=False)
    db_session.add(p)
    await db_session.commit()

    # 分发到未配置凭据的外部渠道（amazon）——生成待审批任务
    r = await client.post("/v1/erp/distribution/run", headers=h, json={
        "channel": "amazon", "langs": ["en"], "only_inactive": True})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]

    # 审批 → 发布失败（缺凭据）→ run 应为 failed 且含失败明细
    r = await client.post(f"/v1/erp/agent/runs/{run_id}/approve", headers=h)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "failed", run
    assert run.get("output", {}).get("failed"), run
    assert run["output"]["failed"][0]["product_id"] == p.id
    assert "未配置凭据" in run["output"]["failed"][0]["error"]
    assert run.get("error"), run
