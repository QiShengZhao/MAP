"""商家收入报表（结算台账聚合 + CSV 导出）与提现支付通道网关（沙箱桩）。

覆盖：
- 收入报表 JSON 聚合正确（销售额/抽成/净收入）
- 收入报表 CSV 导出（带 BOM、含表头与合计行）
- 支付通道网关默认沙箱桩成功；端到端打款 approve 标记 paid 并写 external_ref
"""
import pytest
from sqlalchemy import select

from thor.domain.models import SellerShop, Tenant
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import SellerLedgerEntry
from MAPstore.backend.domain import erp_models  # noqa: F401  注册 erp_* 表（含 erp_outbox_events）到 Base.metadata

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register",
                             json={**cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


def _patch_stripe(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        return {"id": "cs_1", "url": "https://checkout.test/c"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _platform_tenant(db):
    pt = await db.scalar(select(Tenant).where(Tenant.slug == "platform"))
    if not pt:
        pt = Tenant(name="平台自营", slug="platform", plan="enterprise")
        db.add(pt)
        await db.flush()
    return pt


async def _mk_shop_catalog(db, tid: str, products: list[tuple[str, int]]):
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.commerce_order_models import ShippingZone

    zone = ShippingZone(tenant_id=tid, name="US", countries=["US"],
                        base_fee_cents=300, addl_item_fee_cents=100)
    db.add(zone)
    await db.flush()
    for name, price in products:
        db.add(Product(tenant_id=tid, name=name, price_cents=price, stock=10,
                       zone_id=zone.id, payment_provider="stripe"))
    await db.commit()


async def _platform_admin(client, db, email="boss-rep@x.com"):
    from thor.domain.models import User

    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": email.split("@")[0]})
    u = await db.scalar(select(User).where(User.email == email))
    u.is_platform_admin = True
    await db.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _paid_seller_order(client, db_session, monkeypatch, tenant_id,
                             email, rate_bps=1000, slug=None, price=10000):
    from MAPstore.services.shop_order.api import confirm_shop_order

    _patch_stripe(monkeypatch)
    await _mk_shop_catalog(db_session, tenant_id, [("Settle Item", price)])
    db_session.add(SellerShop(tenant_id=tenant_id, store_name="Settle Shop",
                              store_slug=slug or "settle-shop",
                              status="active", commission_rate_bps=rate_bps))
    await db_session.commit()
    pid = (await db_session.scalars(select(Product).where(
        Product.tenant_id == tenant_id))).first().id
    r = await client.post("/v1/shop/orders", json={
        "product_id": pid, "qty": 1, "address": ADDR,
        "guest_email": email, "shop": slug or "settle-shop"})
    assert r.status_code == 200, r.text
    order_no = r.json()["order_no"]
    assert await confirm_shop_order(db_session, order_no, "pi_settle")
    await db_session.commit()
    return order_no


async def test_income_report_json_and_csv(client, db_session, monkeypatch):
    """收入报表：JSON 聚合正确 + CSV 导出含 BOM/表头/合计。"""
    reg, h = await _register(client, "rep1@x.com", "rep-1")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid, "b@x.com",
                             rate_bps=1000, slug="rep-shop", price=10000)

    # JSON 聚合
    r = await client.get("/v1/erp/settlement/report", headers=h,
                         params={"period": "month"})
    assert r.status_code == 200
    body = r.json()
    assert body["currency"] == "USD"
    assert len(body["rows"]) >= 1
    assert body["totals"]["sales_cents"] == 10000
    assert body["totals"]["commission_cents"] == 1000
    assert body["totals"]["net_cents"] == 9000

    # CSV 导出
    r2 = await client.get("/v1/erp/settlement/report", headers=h,
                          params={"format": "csv"})
    assert r2.status_code == 200
    assert "text/csv" in r2.headers["content-type"]
    assert "attachment" in r2.headers.get("content-disposition", "")
    text = r2.text
    assert text.startswith("\ufeff")
    assert "期间" in text and "合计" in text
    assert "100.00" in text          # 销售额 10000 分 → 100.00
    assert "10.00" in text           # 抽成 1000 分 → 10.00


async def test_payout_gateway_stub_and_settle(client, db_session, monkeypatch):
    """支付通道网关默认沙箱桩成功；端到端打款 approve 标记 paid + external_ref。"""
    from MAPstore.backend.platform_services.payout_gateway import get_payout_gateway

    gw = get_payout_gateway()
    assert gw.provider == "stub"     # 默认沙箱，不真实出金
    res = await gw.payout(amount_cents=5000, currency="USD", method="bank",
                          account_info="HK****1234", payout_id="p1",
                          tenant_id="t1")
    assert res.success and res.transaction_id.startswith("stub_")

    # 端到端：申请 → 平台打款
    reg, h = await _register(client, "rep2@x.com", "rep-2")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid, "b2@x.com",
                             rate_bps=2000, slug="rep2-shop", price=10000)  # 余额 8000
    r = await client.post("/v1/erp/payouts", headers=h, json={"amount_cents": 5000})
    assert r.status_code == 200
    pid = r.json()["payout"]["id"]

    ah = await _platform_admin(client, db_session, "boss-rep@x.com")
    r = await client.post(f"/v1/platform/payouts/{pid}/settle", headers=ah,
                          json={"approve": True})
    assert r.status_code == 200
    p = r.json()["payout"]
    assert p["status"] == "paid"
    assert p["external_ref"].startswith("stub_")
    # 台账核实：paid 不改已冻结金额
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 3000


async def test_income_report_preset_pagination_ratios(client, db_session,
                                                      monkeypatch):
    """收入报表：时间预设、分页、净费率/抽成率列。"""
    reg, h = await _register(client, "rep3@x.com", "rep-3")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid, "b3@x.com",
                             rate_bps=1000, slug="rep3-shop", price=10000)

    # 时间预设 30d（数据均为近期，应被包含）
    r = await client.get("/v1/erp/settlement/report", headers=h,
                         params={"period": "month", "preset": "30d"})
    assert r.status_code == 200
    body = r.json()
    assert body["preset"] == "30d"
    assert body["totals"]["sales_cents"] == 10000
    # 净费率=0.9、抽成率=0.1
    assert body["totals"]["net_rate"] == 0.9
    assert body["totals"]["commission_rate"] == 0.1
    row = body["rows"][0]
    assert row["net_rate"] == 0.9 and row["commission_rate"] == 0.1

    # 分页：按月桶少，按日分页验证（limit=1 返回 1 行）
    r = await client.get("/v1/erp/settlement/report", headers=h,
                         params={"period": "day", "limit": 1, "offset": 0})
    assert r.status_code == 200
    assert len(r.json()["rows"]) == 1
    assert r.json()["total_buckets"] >= 1

    # CSV 含费率列（90.00% / 10.00%）
    r2 = await client.get("/v1/erp/settlement/report", headers=h,
                          params={"format": "csv", "preset": "30d"})
    assert r2.status_code == 200
    assert "90.00%" in r2.text and "10.00%" in r2.text


async def test_payout_webhook_sandbox(client, db_session, monkeypatch):
    """沙箱 webhook：按 external_ref 回写提现单状态（failed 保持 requested）。"""
    from MAPstore.backend.domain.commerce_order_models import SellerPayout

    reg, h = await _register(client, "rep4@x.com", "rep-4")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid, "b4@x.com",
                             rate_bps=1000, slug="rep4-shop", price=10000)
    r = await client.post("/v1/erp/payouts", headers=h,
                          json={"amount_cents": 5000})
    pid = r.json()["payout"]["id"]

    # 手动置 external_ref 并保持在 requested，模拟已提交至支付机构但待回调
    payout = await db_session.get(SellerPayout, pid)
    payout.external_ref = "ext_abc_123"
    await db_session.commit()

    # 模拟支付机构回调：failed → 保持 requested，记录失败
    rw = await client.post("/v1/platform/payouts/webhook", json={
        "provider": "stripe", "external_ref": "ext_abc_123", "status": "failed"})
    assert rw.status_code == 200 and rw.json()["updated"] is True
    p = (await client.get("/v1/erp/payouts", headers=h)).json()["payouts"]
    p = next(x for x in p if x["id"] == pid)
    assert p["status"] == "requested"
    assert "通道回调失败" in p["admin_note"]


async def test_settle_payout_gateway_failure_keeps_requested(client, db_session,
                                                            monkeypatch):
    """真实通道失败（无 key 返回 success=False）：保持 requested + 记录错误，不阻断。"""
    from MAPstore.backend.platform_services.payout_gateway import (PayoutGateway,
                                                      PayoutResult,
                                                      get_payout_gateway)

    class FailingGW(PayoutGateway):
        provider = "failing"

        async def payout(self, **kw):
            return PayoutResult(success=False, provider="failing",
                                error="simulated failure")

    monkeypatch.setattr("MAPstore.backend.platform_services.payout_gateway.get_payout_gateway",
                        lambda: FailingGW())

    reg, h = await _register(client, "rep5@x.com", "rep-5")
    stid = reg["tenant_id"]
    await _paid_seller_order(client, db_session, monkeypatch, stid, "b5@x.com",
                             rate_bps=1000, slug="rep5-shop", price=10000)
    r = await client.post("/v1/erp/payouts", headers=h,
                          json={"amount_cents": 5000})
    pid = r.json()["payout"]["id"]
    ah = await _platform_admin(client, db_session, "boss-rep5@x.com")
    r = await client.post(f"/v1/platform/payouts/{pid}/settle", headers=ah,
                          json={"approve": True})
    assert r.status_code == 200
    p = r.json()["payout"]
    assert p["status"] == "requested"        # 钱没出去，保持待处理
    assert "打款失败" in p["admin_note"]
    # 余额仍冻结（未变 paid）：净 9000 - 冻结 5000 = 4000
    assert (await client.get("/v1/erp/settlement",
                             headers=h)).json()["balance_cents"] == 4000


async def test_alembic_revision_ci_check(client, db_session):
    """迁移 revision 健康检查：无重复 revision id、单一 head（防 0072 双写回归）。"""
    import subprocess
    import sys

    script = "scripts/check_alembic_revisions.py"
    proc = subprocess.run([sys.executable, script], cwd=".",
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "单一 head" in proc.stdout
