"""渠道连接器与电商自主导入流程测试。

覆盖：
- get_connector 注册表：self→SelfConnector，1688→Ali1688SupplyConnector，未知→Stub
- SelfConnector 双向打通：publish_product 上架+本地化、pull_orders 订单回流、sync_inventory 一致性
- Ali1688SupplyConnector：fetch_offers / pull_products 只拉取并归一化供货数据，不写 Catalog
- /channels/connections/self/sync 真正分发（库存核对+订单回流）
- /channels/connections/1688/sync 供货源拉取 → 冻结预览；仅显式 apply 才创建商城草稿
- 默认 ERP 不发布旧 /v1/erp/distribution/run 及 Agent 审批旁路
"""
import urllib.error

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain import erp_models  # noqa: F401 注册 erp_* 表（含 erp_outbox_events）
from MAPstore.services.shop_erp.connectors import (
    get_connector, channel_kind, SelfConnector, Ali1688SupplyConnector,
    StubConnector, ManualWebhookConnector, AmazonConnector, TemuConnector,
    TikTokConnector, connector_runtime_status,
    _sign_alibaba, _sign_temu, _sign_tiktok,
)
from MAPstore.services.shop_erp.source_adapters import get_source_adapter
from thor.platform.infra.service_client import CatalogClient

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
    assert isinstance(get_connector("manual"), ManualWebhookConnector)
    assert channel_kind("self") == "self"
    assert channel_kind("1688") == "supply"
    assert channel_kind("amazon") == "external"
    assert channel_kind("manual") == "service"


async def test_unknown_connector_has_explicit_unavailable_state():
    connector = get_connector("not-a-provider")
    result = await connector.health(db=None, auth=_Auth("t_unknown"))
    state = connector_runtime_status("not-a-provider")
    assert result.success is False
    assert result.data["channel"] == "not-a-provider"
    assert result.data["connector_state"] == "unavailable"
    assert state["registered"] is False
    assert state["availability"] == "unavailable"
    assert state["sync_enabled"] is False


async def test_self_connector_publish_and_pull(client, db_session):
    # Connector reads/writes cross the real Catalog/Order ASGI owner mesh.
    # ``db_session`` is only used to seed and verify owner rows.
    auth = _Auth("t_self")
    p = Product(tenant_id="t_self", name="Test SKU", price_cents=1990,
                stock=10, category_id="c1", active=False,
                names={"ja": "テスト SKU"})
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    sc = SelfConnector()
    r = await sc.publish_product(db=db_session, auth=auth, product_id=p.id,
                                  langs=["en", "ja"])
    assert r.success and r.data["active"] is True
    await db_session.refresh(p)
    assert p.active is True
    assert p.names.get("en") == "Test SKU"
    assert p.names.get("ja") == "テスト SKU"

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
    assert inv.success and inv.data["updated"] >= 1
    listing = await db_session.scalar(select(erp_models.ErpChannelListing).where(
        erp_models.ErpChannelListing.tenant_id == auth.tenant_id,
        erp_models.ErpChannelListing.product_id == p.id,
        erp_models.ErpChannelListing.channel == "self"))
    snapshot = listing.metadata_json["inventory_snapshot"]
    assert snapshot["source"] == "catalog"
    assert snapshot["stock"] == 10 and snapshot["active"] is False
    assert inv.data["source"] == "catalog_inventory_snapshot"


async def test_self_connector_rejects_missing_catalog_translation(client, db_session):
    auth = _Auth("t_self_translation")
    p = Product(tenant_id=auth.tenant_id, name="Source title", price_cents=100,
                stock=1, category_id="c1", active=False)
    db_session.add(p)
    await db_session.commit()

    result = await SelfConnector().publish_product(
        db=db_session, auth=auth, product_id=p.id, langs=["ja"])
    assert result.success is False
    assert result.error == "translation_unavailable:ja"
    await db_session.refresh(p)
    assert p.active is False


async def test_1688_supply_connector_fetch_and_pull_products(client, db_session):
    """供货连接器只能读取/归一化数据，不能借 Agent 直接写入商城。"""
    auth = _Auth("t_supply")
    c = Ali1688SupplyConnector(channel="1688")
    f = await c.fetch_offers(db=db_session, auth=auth, limit=20)
    assert f.success and f.data["stub"] is True
    offers = f.data["offers"]
    assert len(offers) == 12  # 确定性 stub 目录：12 个差异化品类

    pulled = await c.pull_products(db=db_session, auth=auth, limit=20)
    assert pulled.success
    assert pulled.data["count"] == 12
    assert pulled.data["products"][0]["external_id"] == "1688-SKU-0001"
    assert pulled.data["products"][0]["name"]

    # 兼容的供货导入入口也只能生成冻结预览；它不能创建 Agent Run 或
    # 直接调用 Catalog 写接口。
    frozen = await c.ingest_offers(db=db_session, auth=auth, limit=20)
    assert frozen.success
    assert frozen.data["mode"] == "import_preview"
    assert frozen.data["requires_apply"] is True
    assert frozen.data["batch_id"] and frozen.data["preview_token"]
    # ``pull_products`` is a read-only connector operation.  Catalog writes
    # are permitted only after the ERP data-transfer preview is explicitly
    # applied by an authenticated operator.
    products = (await db_session.scalars(select(Product).where(
        Product.tenant_id == auth.tenant_id))).all()
    assert products == []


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


async def test_self_sync_and_1688_preview_require_explicit_apply(client, db_session):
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

    # 供货源必须先保存连接配置；测试环境的 fixture 是显式 test mode，
    # 不会让生产环境把未配置渠道误报为已接入。
    configured = await client.put(
        "/v1/erp/channels/connections/1688", headers=h,
        json={"provider": "1688"})
    assert configured.status_code == 200, configured.text
    assert configured.json()["status"] == "configured"

    # 供货源同步只产生不可变预览，不会在没有人工显式确认时写入 Catalog。
    r1688 = await client.post("/v1/erp/channels/connections/1688/sync",
                              headers=h)
    assert r1688.status_code == 200, r1688.text
    supply = r1688.json()
    preview = supply["result"]
    assert supply["ok"] is True
    assert supply["kind"] == "supply"
    assert preview["mode"] == "import_preview"
    assert preview["requires_apply"] is True
    assert preview["apply_endpoint"] == "/v1/erp/data-transfer/import/apply"
    assert preview["batch_id"] and preview["preview_token"]
    assert preview["input_digest"] and preview["created"] >= 1

    before = await CatalogClient().tenant_products(tid, limit=50, db=db_session)
    assert [row["id"] for row in before] == [p.id]

    # 缺确认令牌必须拒绝，且仍不产生商城草稿。
    rejected = await client.post("/v1/erp/data-transfer/import/apply", headers=h,
                                 json={"batch_id": preview["batch_id"],
                                       "input_digest": preview["input_digest"],
                                       "operation_key": "channel-1688-apply"})
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"] == "preview_token is required"
    assert await CatalogClient().tenant_products(
        tid, limit=50, db=db_session) == before

    applied = await client.post("/v1/erp/data-transfer/import/apply", headers=h,
                                json={"batch_id": preview["batch_id"],
                                      "preview_token": preview["preview_token"],
                                      "input_digest": preview["input_digest"],
                                      "operation_key": "channel-1688-apply"})
    assert applied.status_code == 200, applied.text
    outcome = applied.json()
    assert outcome["ok"] is True
    assert outcome["status"] == "succeeded"
    assert outcome["created"] >= 1

    after = await CatalogClient().tenant_products(tid, limit=50, db=db_session)
    assert len(after) == len(before) + outcome["created"]
    imported = [row for row in after if row["id"] not in {p.id}]
    assert imported and all(row["active"] is False for row in imported)

    # 同一 apply key 的网络重试复用已落库结果，而不会重复创建商品。
    replay = await client.post("/v1/erp/data-transfer/import/apply", headers=h,
                               json={"batch_id": preview["batch_id"],
                                     "preview_token": preview["preview_token"],
                                     "input_digest": preview["input_digest"],
                                     "operation_key": "channel-1688-apply"})
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent"] is True
    assert await CatalogClient().tenant_products(
        tid, limit=50, db=db_session) == after


async def test_default_erp_does_not_mount_legacy_distribution_route(client):
    """铺货与 Agent 审批不属于独立电商运行面，不能通过遗留路由旁路。"""
    _, headers = await _register(client, "dist-isolated@x.com", "dist-isolated")
    response = await client.post("/v1/erp/distribution/run", headers=headers,
                                 json={"channel": "amazon", "langs": ["en"]})
    assert response.status_code == 404


async def test_self_sync_reports_order_owner_outage(client, monkeypatch):
    """Owner RPC outages must not be reported as a connected self channel."""
    from thor_platform.config import settings

    _, headers = await _register(client, "chan-owner-down@x.com",
                                 "chan-owner-down")
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "")
    response = await client.post(
        "/v1/erp/channels/connections/self/sync", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["status"] == "unavailable"
    assert "orders" in body["result"]["errors"]
    assert body["result"]["orders"] == {}
    rows = (await client.get("/v1/erp/channels/connections",
                             headers=headers)).json()["connections"]
    self_row = next(row for row in rows if row["channel"] == "self")
    assert self_row["status"] == "unavailable"
    assert self_row["sync_enabled"] is True  # owner outage can be retried


async def test_unconfigured_and_unknown_syncs_fail_closed(client, monkeypatch):
    """A failed provider/unknown channel is never reported as connected."""
    from thor_platform.config import settings

    _, headers = await _register(client, "chan-fail-closed@x.com",
                                 "chan-fail-closed")
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SUPPLY_1688_APP_KEY", "")
    monkeypatch.setattr(settings, "SUPPLY_1688_API_SECRET", "")

    supply = await client.post(
        "/v1/erp/channels/connections/1688/sync", headers=headers)
    assert supply.status_code == 200, supply.text
    assert supply.json()["ok"] is False
    assert supply.json()["status"] == "not_configured"
    assert supply.json()["result"]["error"]

    unknown = await client.post(
        "/v1/erp/channels/connections/not-a-provider/sync", headers=headers)
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["ok"] is False
    assert unknown.json()["status"] == "unavailable"
    assert unknown.json()["result"]["connection"]["registered"] is False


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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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
    from thor_platform.config import settings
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


async def test_external_channel_sync_reads_without_publishing(
        client, db_session, monkeypatch):
    """外部渠道同步只拉取订单/库存，不会把旧铺货审批隐式塞回 ERP。"""
    from thor_platform.config import settings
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
        if "/orders/v0/orders" in url:
            return {"payload": {"Orders": []}}
        return {}

    monkeypatch.setattr(AmazonConnector, "_http_json", fake_http)
    reg, h = await _register(client, "dist-amz@x.com", "dist-amz")
    tid = reg["tenant_id"]
    p = Product(tenant_id=tid, name="Dist Amazon", price_cents=1990,
                stock=2, active=False)
    db_session.add(p)
    await db_session.commit()
    await db_session.refresh(p)

    configured = await client.put(
        "/v1/erp/channels/connections/amazon", headers=h,
        json={"provider": "amazon"})
    assert configured.status_code == 200, configured.text
    assert configured.json()["status"] == "configured"

    response = await client.post("/v1/erp/channels/connections/amazon/sync",
                                 headers=h)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["kind"] == "external"
    assert body["result"]["orders"]["count"] == 0
    assert body["result"]["inventory"]["count"] == 0
    # 同步走了真实连接器的 LWA + 订单读取分支，但没有发生 listing 写调用。
    assert any("api.amazon.com/auth/o2/token" in url for url, _, _ in calls)
    assert any("/orders/v0/orders" in url for url, _, _ in calls)
    assert not any("/listings/2021-08-01/items/" in url for url, _, _ in calls)
    listing = await db_session.scalar(select(erp_models.ErpChannelListing).where(
        erp_models.ErpChannelListing.tenant_id == tid,
        erp_models.ErpChannelListing.product_id == p.id,
        erp_models.ErpChannelListing.channel == "amazon"))
    assert listing is None


async def test_external_channel_sync_surfaces_unconfigured_credentials(client):
    """未配外部渠道凭据时，独立电商明确失败而不会创建审批/刊登任务。"""
    _, headers = await _register(client, "dist-fail@x.com", "dist-fail")
    response = await client.post("/v1/erp/channels/connections/amazon/sync",
                                 headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["kind"] == "external"
    assert body["status"] == "not_configured"
    assert "未配置凭据" in body["result"]["error"]


async def test_channel_list_projects_stale_unknown_rows_as_unavailable(
        client, db_session):
    """A legacy arbitrary row cannot claim a live integration in the UI API."""
    reg, headers = await _register(client, "chan-stale@x.com", "chan-stale")
    db_session.add(erp_models.ErpChannelConnection(
        tenant_id=reg["tenant_id"], channel="legacy-marketplace",
        provider="webhook", status="connected",
        capabilities={"catalog": True, "orders": True},
        last_error=""))
    await db_session.commit()

    response = await client.get("/v1/erp/channels/connections", headers=headers)
    assert response.status_code == 200, response.text
    rows = {row["channel"]: row for row in response.json()["connections"]}
    assert rows["legacy-marketplace"]["status"] == "unavailable"
    assert rows["legacy-marketplace"]["registered"] is False
    assert rows["legacy-marketplace"]["sync_enabled"] is False
    assert rows["legacy-marketplace"]["capabilities"] == {}
    assert rows["factory"]["status"] == "unavailable"
    assert rows["amazon"]["status"] == "not_configured"


async def test_unknown_channel_configuration_is_rejected_and_manual_is_service_only(
        client):
    _, headers = await _register(client, "chan-manual@x.com", "chan-manual")
    unknown = await client.put("/v1/erp/channels/connections/unknown-channel",
                               headers=headers, json={"provider": "anything"})
    assert unknown.status_code == 422

    manual = await client.put("/v1/erp/channels/connections/manual",
                              headers=headers, json={
        "provider": "webhook",
        "config": {"follow_up_url": "https://supplier.example/follow-up"},
    })
    assert manual.status_code == 200, manual.text
    assert manual.json()["status"] == "configured"
    connection = manual.json()["connection"]
    assert connection["availability"] == "service_only"
    assert connection["sync_enabled"] is False
    assert connection["capabilities"] == {"supplier_follow_up": True}

    denied = await client.post("/v1/erp/channels/connections/manual/sync",
                               headers=headers)
    assert denied.status_code == 200, denied.text
    assert denied.json()["ok"] is False
    assert denied.json()["status"] == "unavailable"
