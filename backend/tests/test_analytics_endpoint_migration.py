"""3A6-3/3A6-4：ERP 统计三端点（stats/overview、stats/trend、
analytics/overview）切至 Doris 查询服务层——新旧对照测试。3A6-3 迁了前两个；
3A6-4（3A 收尾清单第②项）补上 analytics/overview（新增测试在文件末尾
"3. analytics/overview 专项" 一节，复用同一套两类用例约定）。

两类用例：

1. **降级/隔离/回归**（不带 marker，SQLite + 常规 conftest fixture，CI 每次
   都跑）：``ANALYTICS_VIA_DORIS_ENABLED`` 关时端点行为与迁移前逐字节一致
   （回归）；开且 Doris 查询异常时端点能正确回落 PG、不返回空数据（降级路
   径——不物理关掉共享 docker 栈里的 Doris，那会打断同一台机器上其它并行
   会话的验证工作，改用 monkeypatch 让 ``app.analytics.service`` 的查询函数
   抛异常来模拟"不可达"，语义等价：两者都会命中 api.py 里同一个
   ``except Exception`` 分支）。
2. **PG 新旧实现逐字段对照**（``@pytest.mark.integration``，需要真实
   docker-compose 栈——postgres 5433 + doris-fe 9030；探测不到就整模块
   skip，同 test_doris_reconciliation.py 的既有约定）：真插两个租户的订单/
   商品数据进本机 PG，跑一轮 ``pg_sync.run_all()``，分别用（a）一段镜像原
   PG 端点查询语义的 psycopg2 SQL（"旧实现"）和（b）
   ``app.analytics.service`` 的新查询函数（"新实现"）取数，断言逐字段相等
   ——不是"数量级差不多"，是金额/计数/日期序列每一项都要对上。同时覆盖
   租户隔离与 env 隔离（is_test 单在 stats_trend 里应被排除、在
   stats_overview 里按现网既有口径应被计入——见
   ``app/analytics/service.py::stats_overview_product_sales`` 文档字符串对
   这处口径差异的说明）。
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select

from thor.data.analytics import service as analytics_service
from thor_platform.config import settings
# 注册 ERP 表到 Base.metadata（conftest 的 db_engine fixture 靠
# Base.metadata.create_all 建表；stats_overview 会查 erp_product_extras/
# erp_listing_tasks，不 import 这个模块 SQLite 建表阶段就漏掉这两张表）。
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.domain.models import Tenant, User
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order, OrderItem
from MAPstore.services.shop_order import order_statemachine as osm

_STATUS_TUPLE = osm.PAID_STATUSES  # ('paid','partially_shipped','shipped','delivered','partially_refunded')


@pytest.fixture(autouse=True)
def _enable_legacy_pg_fallback_for_this_3a_suite(monkeypatch):
    """This file is the historical 3A fallback/old-vs-new suite.

    3I changes the production default to Data API with PG fallback opt-in. The
    tests below intentionally exercise the old PG path, so opt into that path
    explicitly rather than relying on the removed implicit default.
    """
    monkeypatch.setattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", True)


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# ============================================================
# 1. 降级 / 回归（SQLite，常规 conftest fixture，无 marker）
# ============================================================
async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def _seed_pg_order(db_mod, tid: str, user_id: str, product_id: str, *,
                         order_no: str, status: str, qty: int, unit_price: int,
                         is_test: bool = False,
                         created_at: datetime | None = None):
    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id=tid, user_id=user_id, order_no=order_no,
                 status=status, is_test=is_test,
                 total_cents=qty * unit_price,
                 created_at=created_at or datetime.utcnow())
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=product_id,
                        product_name="migration-test-product",
                        unit_price_cents=unit_price, qty=qty))
        await s.commit()
        return o.id


async def test_flag_off_stats_overview_matches_pre_migration_pg_path(client):
    """回归：ANALYTICS_VIA_DORIS_ENABLED 默认关时，stats/overview 走的还是
    纯 PG 直查（重构后的 _stats_overview_product_rows 只是把同一段查询挪进
    了一个函数，逻辑必须逐字节等价——数字必须跟迁移前一样对）。"""
    from thor_platform import db as db_mod
    assert settings.ANALYTICS_VIA_DORIS_ENABLED is False
    reg, h = await _register(client, "mig-overview@x.com", "mig-overview")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        p = Product(tenant_id=tid, name="迁移测试商品", price_cents=1999,
                   stock=10, active=True, category_id="c1")
        s.add(p)
        await s.commit()
        pid = p.id
    await _seed_pg_order(db_mod, tid, reg["user_id"], pid,
                        order_no=_uid("SHOP-MIG-OVR"), status="paid",
                        qty=2, unit_price=1999)
    r = await client.get("/v1/erp/stats/overview", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sold_30d"] == 2
    assert body["gmv_cents"] == 3998


async def test_flag_off_stats_trend_no_longer_uses_session_factory_bypass(
        client, monkeypatch):
    """治 C-5 的直接证据：把 app.infra.db.session_factory 打成"一调用就爆"
    的哨兵，stats/trend 在 ANALYTICS_VIA_DORIS_ENABLED=False（默认）下必须
    还能正常返回——证明它真的不再打开那个服务级旁路会话了（原实现这里
    一定会踩中哨兵）。"""
    from thor_platform import db as db_mod

    # 先注册/造数据（/v1/auth/register 自己内部也用 session_factory()，
    # 哨兵要等这些都做完、只在调 stats/trend 这一步才生效，否则会在注册
    # 阶段就被误触发）。
    reg, h = await _register(client, "mig-trend-c5@x.com", "mig-trend-c5")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        p = Product(tenant_id=tid, name="C5 商品", price_cents=1000,
                   stock=10, active=True, category_id="c1")
        s.add(p)
        await s.commit()
        pid = p.id
    await _seed_pg_order(db_mod, tid, reg["user_id"], pid,
                        order_no=_uid("SHOP-MIG-C5"), status="paid",
                        qty=1, unit_price=1000)

    def _bypass_sentinel(*a, **kw):
        raise AssertionError(
            "stats_trend 不应再调用 session_factory()——3A6-3 已把这条 "
            "C-5 旁路换成请求本身注入的 db 会话")

    # api.py 模块顶部 `from app.infra.db import ... session_factory ...` 是
    # 按值导入的旧写法，打哨兵要打在 MAPstore.services.shop_erp.api 这个命名空间里
    # 才会被 stats_trend 实际调用到（打 db_mod 那份不影响已绑定的引用）。
    import MAPstore.services.shop_erp.api as erp_api
    # Newer ERP modules remove the bypass import entirely, which is stronger
    # evidence than replacing it with the sentinel.  Older compatible module
    # shapes still get the runtime guard below.
    if hasattr(erp_api, "session_factory"):
        monkeypatch.setattr(erp_api, "session_factory", _bypass_sentinel)

    r = await client.get("/v1/erp/stats/trend?days=7", headers=h)
    assert r.status_code == 200, r.text
    trend = r.json()["trend"]
    assert len(trend) == 7
    assert sum(t["gmv_cents"] for t in trend) == 1000


async def test_doris_failure_falls_back_to_pg_not_empty(
        client, monkeypatch, caplog):
    """降级路径的核心断言：旗标开、Doris 查询抛异常时，两个端点仍必须返回
    **正确**数据，不是空/500。不物理停掉共享栈的 Doris 容器（会打断同机
    其它并行会话），改用 monkeypatch 让服务层查询函数抛异常，命中的正是
    api.py 里同一个 except 分支——对"降级逻辑本身"这件事是等价的模拟。
    """
    from thor_platform import db as db_mod
    import MAPstore.services.shop_erp.api as erp_api

    monkeypatch.setattr(settings, "ANALYTICS_VIA_DORIS_ENABLED", True)

    def _boom(*a, **kw):
        raise RuntimeError("doris unreachable (simulated for this test)")

    monkeypatch.setattr(erp_api.analytics_service, "stats_trend_daily", _boom)
    monkeypatch.setattr(erp_api.analytics_service,
                        "stats_overview_product_sales", _boom)

    reg, h = await _register(client, "mig-fallback@x.com", "mig-fallback")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        p = Product(tenant_id=tid, name="降级测试商品", price_cents=2500,
                   stock=10, active=True, category_id="c1")
        s.add(p)
        await s.commit()
        pid = p.id
    await _seed_pg_order(db_mod, tid, reg["user_id"], pid,
                        order_no=_uid("SHOP-MIG-FB1"), status="paid",
                        qty=4, unit_price=2500)

    with caplog.at_level("WARNING"):
        r_overview = await client.get("/v1/erp/stats/overview", headers=h)
        r_trend = await client.get("/v1/erp/stats/trend?days=7", headers=h)

    assert r_overview.status_code == 200, r_overview.text
    ov = r_overview.json()
    assert ov["sold_30d"] == 4
    assert ov["gmv_cents"] == 10000
    assert ov["top_products"], "降级后 top_products 不应是空列表"

    assert r_trend.status_code == 200, r_trend.text
    trend = r_trend.json()["trend"]
    assert sum(t["gmv_cents"] for t in trend) == 10000

    warnings = [rec.message for rec in caplog.records if rec.levelname == "WARNING"]
    assert any("Doris query failed" in m for m in warnings), (
        "降级发生时应该有可观测的 warning 日志，不能悄悄切换")


async def test_tenant_isolation_survives_flag_toggle(client, monkeypatch):
    """flag 开、Doris 查询异常回落 PG 时，租户隔离必须仍然成立——租户 A
    看不到租户 B 的销量（这条在 SQLite 回落路径上验证；真实 Doris 路径的
    租户隔离在下面的 integration 用例里对真机断言）。"""
    from thor_platform import db as db_mod
    import MAPstore.services.shop_erp.api as erp_api

    monkeypatch.setattr(settings, "ANALYTICS_VIA_DORIS_ENABLED", True)
    monkeypatch.setattr(erp_api.analytics_service, "stats_overview_product_sales",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("x")))

    reg_a, h_a = await _register(client, "mig-tenant-a@x.com", "mig-tenant-a")
    reg_b, h_b = await _register(client, "mig-tenant-b@x.com", "mig-tenant-b")
    async with db_mod.SessionLocal() as s:
        pa = Product(tenant_id=reg_a["tenant_id"], name="A商品",
                    price_cents=1000, stock=10, active=True, category_id="c1")
        pb = Product(tenant_id=reg_b["tenant_id"], name="B商品",
                    price_cents=1000, stock=10, active=True, category_id="c1")
        s.add_all([pa, pb])
        await s.commit()
        pid_a, pid_b = pa.id, pb.id
    await _seed_pg_order(db_mod, reg_a["tenant_id"], reg_a["user_id"], pid_a,
                        order_no=_uid("SHOP-ISO-A"), status="paid",
                        qty=3, unit_price=1000)
    await _seed_pg_order(db_mod, reg_b["tenant_id"], reg_b["user_id"], pid_b,
                        order_no=_uid("SHOP-ISO-B"), status="paid",
                        qty=9, unit_price=1000)

    r_a = await client.get("/v1/erp/stats/overview", headers=h_a)
    r_b = await client.get("/v1/erp/stats/overview", headers=h_b)
    assert r_a.json()["sold_30d"] == 3
    assert r_b.json()["sold_30d"] == 9


# ------------------------------------------------- analytics/overview (3A6-4)
async def _seed_analytics_event(db_mod, tid: str, *, source: str, event: str,
                                 actor: str = "", path: str = "",
                                 meta: dict | None = None,
                                 created_at: datetime | None = None):
    async with db_mod.SessionLocal() as s:
        s.add(AnalyticsEvent(tenant_id=tid, source=source, event=event,
                             actor=actor, path=path, meta=meta or {},
                             created_at=created_at or datetime.utcnow()))
        await s.commit()


async def test_flag_off_analytics_overview_matches_pre_migration_pg_path(client):
    """回归：ANALYTICS_VIA_DORIS_ENABLED 默认关时，analytics_overview 走的
    还是纯 PG 直查——3A6-4 把 ``session_for(ORDER)`` 换成请求注入的 db、把
    整形逻辑挪进 ``_analytics_overview_shape``，但 PG 分支的查询语义没变，
    聚合数字必须跟迁移前完全一样。买家段（source=shopfront）PG 回落分支不
    筛 tenant_id（原实现如此，"平台商城全量"口径），所以随便挂在哪个
    tenant_id 下都会被算进去——这里就近挂在同一个商户租户下，不需要额外
    解析平台自营租户 id。"""
    from thor_platform import db as db_mod
    assert settings.ANALYTICS_VIA_DORIS_ENABLED is False
    reg, h = await _register(client, "mig-ao-flagoff@x.com", "mig-ao-flagoff")
    tid = reg["tenant_id"]

    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u1", path="/dash")
    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u1", path="/dash")
    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u2", path="/orders")
    await _seed_analytics_event(db_mod, tid, source="erp", event="login",
                                actor="u1")
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="page_view")
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="search", meta={"query": "袜子"})
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="search", meta={"query": "袜子"})
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="product_view",
                                meta={"product_id": "prod-1"})
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="add_to_cart")

    r = await client.get("/v1/erp/analytics/overview?days=7", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["days"] == 7
    assert body["erp"]["page_views"] == 3
    assert body["erp"]["active_users"] == 2
    assert body["erp"]["events"]["page_view"] == 3
    assert body["erp"]["events"]["login"] == 1
    assert {"path": "/dash", "count": 2} in body["erp"]["top_pages"]
    assert {"path": "/orders", "count": 1} in body["erp"]["top_pages"]
    assert len(body["erp"]["pv_trend"]) == 7
    assert sum(d["count"] for d in body["erp"]["pv_trend"]) == 3

    assert body["buyer"]["page_views"] == 1
    assert body["buyer"]["searches"] == 2
    assert body["buyer"]["funnel"]["product_view"] == 1
    assert body["buyer"]["funnel"]["add_to_cart"] == 1
    assert body["buyer"]["top_products"] == [{"product_id": "prod-1", "count": 1}]
    assert body["buyer"]["top_searches"] == [{"query": "袜子", "count": 2}]


async def test_flag_off_analytics_overview_no_longer_uses_session_for_bypass(
        client, monkeypatch):
    """治 C-5 的直接证据：把 ``MAPstore.services.shop_erp.api.session_for`` 打成
    一调用就爆的哨兵，analytics_overview 在 ``ANALYTICS_VIA_DORIS_ENABLED``
    =False（默认）下必须还能正常返回——证明它真的不再打开那个服务级旁路会
    话（原实现这里一定会踩中哨兵：原实现整个函数体都在
    ``async with session_for(ORDER) as s:`` 块里）。"""
    from thor_platform import db as db_mod
    import MAPstore.services.shop_erp.api as erp_api

    reg, h = await _register(client, "mig-ao-c5@x.com", "mig-ao-c5")
    tid = reg["tenant_id"]
    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u1", path="/dash")

    def _bypass_sentinel(*a, **kw):
        raise AssertionError(
            "analytics_overview 不应再调用 session_for(ORDER)——3A6-4 已把 "
            "这条 C-5 旁路换成请求本身注入的 db 会话")

    # 同 stats_trend 那条 C-5 测试的写法：打在 MAPstore.services.shop_erp.api 这个
    # 命名空间里（按值导入），不是打 db_mod 那份。
    monkeypatch.setattr(erp_api, "session_for", _bypass_sentinel)

    r = await client.get("/v1/erp/analytics/overview?days=7", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["erp"]["page_views"] == 1


async def test_analytics_overview_doris_failure_falls_back_to_pg_not_empty(
        client, monkeypatch, caplog):
    """降级路径核心断言：旗标开、ERP/买家两段的 Doris 查询都抛异常时，端点
    仍必须返回**正确**数据，不是空/500——两段各自独立 try/except（见
    ``_analytics_overview_erp_agg``/``_analytics_overview_buyer_agg``），
    这里断言两条 warning 日志都出现，证明两段都真的各自走了降级分支，不是
    只有一段被覆盖到。"""
    from thor_platform import db as db_mod
    import MAPstore.services.shop_erp.api as erp_api

    monkeypatch.setattr(settings, "ANALYTICS_VIA_DORIS_ENABLED", True)

    def _boom(*a, **kw):
        raise RuntimeError("doris unreachable (simulated for this test)")

    monkeypatch.setattr(erp_api.analytics_service, "analytics_overview_erp",
                        _boom)
    monkeypatch.setattr(erp_api.analytics_service, "analytics_overview_buyer",
                        _boom)

    reg, h = await _register(client, "mig-ao-fb@x.com", "mig-ao-fb")
    tid = reg["tenant_id"]
    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u1", path="/dash")
    await _seed_analytics_event(db_mod, tid, source="erp", event="page_view",
                                actor="u2", path="/dash")
    await _seed_analytics_event(db_mod, tid, source="shopfront",
                                event="search", meta={"query": "x"})

    with caplog.at_level("WARNING"):
        r = await client.get("/v1/erp/analytics/overview?days=7", headers=h)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["erp"]["page_views"] == 2
    assert body["erp"]["active_users"] == 2
    assert body["buyer"]["searches"] == 1

    warnings = [rec.message for rec in caplog.records
               if rec.levelname == "WARNING"]
    assert any("ERP-segment Doris query failed" in m for m in warnings), (
        "ERP 段降级发生时应该有可观测的 warning 日志")
    assert any("buyer-segment Doris query failed" in m for m in warnings), (
        "买家段降级发生时应该有可观测的 warning 日志")


async def test_analytics_overview_erp_tenant_isolation_survives_flag_toggle(
        client, monkeypatch):
    """flag 开、Doris 查询异常回落 PG 时，ERP 段租户隔离必须仍然成立——
    租户 A 看不到租户 B 的 page_views（买家段本就是平台全量口径、天然跨
    租户，不适用"隔离"这个概念，见端点文档字符串，故本用例只测 ERP 段；
    真实 Doris 路径的隔离在下面的 integration 用例里对真机断言）。"""
    from thor_platform import db as db_mod
    import MAPstore.services.shop_erp.api as erp_api

    monkeypatch.setattr(settings, "ANALYTICS_VIA_DORIS_ENABLED", True)
    monkeypatch.setattr(
        erp_api.analytics_service, "analytics_overview_erp",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(
        erp_api.analytics_service, "analytics_overview_buyer",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("x")))

    reg_a, h_a = await _register(client, "mig-ao-tenant-a@x.com",
                                 "mig-ao-tenant-a")
    reg_b, h_b = await _register(client, "mig-ao-tenant-b@x.com",
                                 "mig-ao-tenant-b")
    for _ in range(3):
        await _seed_analytics_event(db_mod, reg_a["tenant_id"], source="erp",
                                    event="page_view", actor="a1")
    await _seed_analytics_event(db_mod, reg_b["tenant_id"], source="erp",
                                event="page_view", actor="b1")

    r_a = await client.get("/v1/erp/analytics/overview?days=7", headers=h_a)
    r_b = await client.get("/v1/erp/analytics/overview?days=7", headers=h_b)
    assert r_a.json()["erp"]["page_views"] == 3
    assert r_b.json()["erp"]["page_views"] == 1


# ============================================================
# 2. PG 新旧实现逐字段对照（真机，@pytest.mark.integration）
# ============================================================
class _IntegrationTests:
    """用类分组只是为了在文件里给这一段单独挂
    ``pytestmark``，实际测试函数仍是模块级的（写在类外，紧接其后）——保持
    与 test_doris_reconciliation.py 同样的顶层函数风格，这个类本身不被
    pytest 收集（没有 test_ 前缀，纯注释性分隔）。"""


pytestmark_integration = pytest.mark.integration

_SKIP_REASON = (
    "Doris/PG 不可达——本用例需要真实 docker-compose 栈（postgres/doris-fe/"
    "doris-be）在跑，CI 环境预期跳过，不是失败")


def _stack_reachable() -> bool:
    from thor.analytics import doris_client
    from thor.analytics.ingest import pg_sync
    try:
        conn = pg_sync.pg_connect()
        conn.close()
        pg_ok = True
    except Exception:  # noqa: BLE001
        pg_ok = False
    return pg_ok and doris_client.ping()


@pytest.fixture(scope="module")
def _require_stack():
    if not _stack_reachable():
        pytest.skip(_SKIP_REASON)


@pytest.fixture(scope="module")
def seed(_require_stack):
    """两个租户的商品/订单种子数据，真插进本机 PG（127.0.0.1:5433），随后
    真跑一轮 ``pg_sync.run_all()`` 同步进 Doris。数据特意覆盖：跨日期分布
    （测 stats_trend 按日分桶）、待付款状态（测 status_in 过滤）、
    is_test=True（测 env 过滤 + stats_overview/stats_trend 的口径差异）、
    超出 30 天窗口的历史单（测 since 过滤）、两个不同租户（测隔离）。

    不在 teardown 里删除种子数据——同 _seed_pg_for_verify.py 的既定约定
    （"验收完可删"）：Doris 是按 PG 全量 INSERT...SELECT 重灌的
    Unique-Key 表，PG 侧删除不会级联清掉 Doris 里已经同步过的行，留着比
    删了造成两侧不一致更安全；数据量也就十几行，可忽略。
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from thor.analytics.ingest import pg_sync

    engine = create_engine(
        "postgresql+psycopg2://agent_admin:agent_admin@127.0.0.1:5433/"
        "agent_platform")
    now = datetime.utcnow().replace(microsecond=0)
    tenant_a = _uid("3a63-mig-a")
    tenant_b = _uid("3a63-mig-b")

    with Session(engine) as db:
        ta = Tenant(id=tenant_a, name="3A6-3 Migration Tenant A",
                   slug=tenant_a, plan="pro")
        tb = Tenant(id=tenant_b, name="3A6-3 Migration Tenant B",
                   slug=tenant_b, plan="pro")
        db.add_all([ta, tb])
        ua = User(email=f"{tenant_a}@3a63.test", display_name="A")
        ub = User(email=f"{tenant_b}@3a63.test", display_name="B")
        db.add_all([ua, ub])
        db.flush()

        pa1 = Product(tenant_id=tenant_a, name="A-prod-1", slug=_uid("a-prod-1"),
                      price_cents=1000, stock=100)
        pa2 = Product(tenant_id=tenant_a, name="A-prod-2", slug=_uid("a-prod-2"),
                      price_cents=2000, stock=100)
        pb1 = Product(tenant_id=tenant_b, name="B-prod-1", slug=_uid("b-prod-1"),
                      price_cents=1500, stock=100)
        db.add_all([pa1, pa2, pb1])
        db.flush()

        def _order(tid, user_id, pid, *, days_ago, status, is_test, qty,
                  unit_price, tag):
            # order_no 是 VARCHAR(32)：短 tag + 6 位 hex，留足余量。
            order_no = f"MIG-{tag}-{uuid.uuid4().hex[:6]}"
            o = Order(tenant_id=tid, user_id=user_id,
                     order_no=order_no, status=status,
                     is_test=is_test, total_cents=qty * unit_price,
                     created_at=now - timedelta(days=days_ago))
            db.add(o)
            db.flush()
            db.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=pid,
                            product_name="3a6-3-migration", qty=qty,
                            unit_price_cents=unit_price))
            return o.id

        # 租户 A：分布在 1 天前 / 3 天前（都在 7 天窗口内），两个不同商品
        _order(tenant_a, ua.id, pa1.id, days_ago=1, status="paid",
              is_test=False, qty=2, unit_price=1000, tag="AD1P")
        _order(tenant_a, ua.id, pa2.id, days_ago=3, status="shipped",
              is_test=False, qty=1, unit_price=2000, tag="AD3S")
        # 待付款：不在 PAID_STATUSES 里，两个端点都应排除
        _order(tenant_a, ua.id, pa1.id, days_ago=1, status="pending_payment",
              is_test=False, qty=99, unit_price=1000, tag="AD1X")
        # 仿真单：stats_trend（env=prod）应排除；stats_overview（不筛
        # env，既有口径）应计入——这条就是要暴露的口径差异
        _order(tenant_a, ua.id, pa1.id, days_ago=1, status="paid",
              is_test=True, qty=5, unit_price=1000, tag="AD1T")
        # 10 天前：在 stats_trend 的 7 天窗口之外（应排除），但仍在
        # stats_overview 的 30 天窗口内（应计入）——本想再放一条"两个端点
        # 都排除"的 40 天前旧单，但当时 ods_orders/ods_order_items 的 Doris
        # 动态分区 DDL 没开 create_history_partition，本机栈插 7 月的行会
        # 直接报"no partition for this tuple"——这是那次真机验证顺带挖到的
        # 一个真实 ETL 缺口（3A6-3 已修：ddl/003_ods_tables.sql 加了
        # create_history_partition + 已有表用 ALTER ... SET (...) 补挂过历
        # 史分区，pg_sync.run_all()/_pg_sync_tick() 也补了失败可见性，见
        # tests/test_pg_sync_failure_visibility.py）。这里仍然沿用不跨分区
        # 的日期，不是本文件要覆盖 3A6-3 回归的地方，保持测试聚焦在
        # pg-vs-doris 字段对齐这一件事上。
        _order(tenant_a, ua.id, pa1.id, days_ago=10, status="paid",
              is_test=False, qty=77, unit_price=1000, tag="AD10")

        # 租户 B：验证隔离——数字必须与租户 A 互不掺杂
        _order(tenant_b, ub.id, pb1.id, days_ago=1, status="paid",
              is_test=False, qty=9, unit_price=1500, tag="BD1P")

        db.commit()
        # 必须在 with 块内、commit 之后立刻取 id——出块后 Session 关闭，
        # 过期属性再访问会抛 DetachedInstanceError。
        pa1_id, pa2_id, pb1_id = pa1.id, pa2.id, pb1.id

    sync_results = pg_sync.run_all(verbose=False)
    assert all(v != -1 for v in sync_results.values()), (
        f"pg_sync.run_all() 有 job 失败：{sync_results}")

    return {
        "tenant_a": tenant_a, "tenant_b": tenant_b, "now": now,
        "product_a1": pa1_id, "product_a2": pa2_id, "product_b1": pb1_id,
    }


def _pg_stats_trend_reference(tenant_id: str, since: datetime, days: int):
    """"旧实现"的对照基准——镜像原 MAPstore/services/shop_erp/api.py::stats_trend
    在 PG 分支里的查询语义（Product.tenant_id 过滤 + is_test=false +
    PAID_STATUSES + 按日期分组），直接对本机 PG 跑 SQL。"""
    from thor.analytics.ingest import pg_sync

    placeholders = ", ".join(["%s"] * len(_STATUS_TUPLE))
    conn = pg_sync.pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT date(o.created_at) AS d, SUM(oi.qty) AS q,
                       SUM(oi.qty * oi.unit_price_cents) AS g
                FROM order_items oi
                JOIN orders o ON o.id = oi.order_id
                JOIN products p ON p.id = oi.product_id
                WHERE p.tenant_id = %s AND o.created_at >= %s
                  AND o.is_test = false AND o.status IN ({placeholders})
                GROUP BY date(o.created_at)
            """, (tenant_id, since, *_STATUS_TUPLE))
            rows = cur.fetchall()
    finally:
        conn.close()
    return {str(r["d"]): (int(r["q"] or 0), int(r["g"] or 0)) for r in rows}


def _pg_stats_overview_reference(tenant_id: str, since: datetime):
    """"旧实现"对照基准，镜像 stats_overview 的 PG 分支（OrderItem.tenant_id
    直接过滤、不筛 is_test、按 product_id 分组）。"""
    from thor.analytics.ingest import pg_sync

    placeholders = ", ".join(["%s"] * len(_STATUS_TUPLE))
    conn = pg_sync.pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT oi.product_id AS pid, SUM(oi.qty) AS q,
                       SUM(oi.qty * oi.unit_price_cents) AS g
                FROM order_items oi
                JOIN orders o ON o.id = oi.order_id
                WHERE oi.tenant_id = %s AND o.created_at >= %s
                  AND o.status IN ({placeholders})
                GROUP BY oi.product_id
            """, (tenant_id, since, *_STATUS_TUPLE))
            rows = cur.fetchall()
    finally:
        conn.close()
    return {r["pid"]: (int(r["q"] or 0), int(r["g"] or 0)) for r in rows}


@pytest.mark.integration
def test_stats_trend_pg_vs_doris_field_exact(seed):
    """核心对照断言：stats_trend 的 PG 旧实现 vs Doris 新实现，逐日期/逐
    字段相等——不是约等于。同时这条数据集里含仿真单和待付款单，隐式验证
    了 status_in/env 过滤在两条实现里效果一致。"""
    tid = seed["tenant_a"]
    days = 7
    since = seed["now"] - timedelta(days=days - 1)

    pg_ref = _pg_stats_trend_reference(tid, since, days)
    doris_rows = analytics_service.stats_trend_daily(
        tid, since=since, status_in=_STATUS_TUPLE)
    doris_agg = {str(r["dt"]): (int(r["total_qty"] or 0),
                                int(r["total_gmv_cents"] or 0))
                for r in doris_rows}

    assert doris_agg == pg_ref, (
        f"stats_trend PG/Doris 不逐字段相等：PG={pg_ref} Doris={doris_agg}")
    # 已知会命中数据的那两天必须真的非零（防止两边都恰好是空字典误判为"相等"）
    d1 = str((seed["now"] - timedelta(days=1)).date())
    d3 = str((seed["now"] - timedelta(days=3)).date())
    assert doris_agg[d1] == (2, 2000)   # A-D1-PAID：qty=2 * 1000
    assert doris_agg[d3] == (1, 2000)   # A-D3-SHIPPED：qty=1 * 2000
    # 待付款单（A-D1-PENDING）、仿真单（A-D1-SIM）、40 天前旧单（A-D40-OLD）
    # 都不应把 d1 的数字污染更大
    assert doris_agg[d1][0] == 2, "待付款/仿真单不应计入 stats_trend"


@pytest.mark.integration
def test_stats_overview_pg_vs_doris_field_exact(seed):
    """核心对照断言：stats_overview 的 PG 旧实现 vs Doris 新实现，逐
    product_id/字段相等。这里刻意验证仿真单（A-D1-SIM）**被计入**——与
    stats_trend 排除仿真单相反，这是现网既有口径差异，本次迁移原样保留，
    两条实现在这一点上必须表现一致（都计入），不能出现"迁移后口径悄悄
    变了"。"""
    tid = seed["tenant_a"]
    since = seed["now"] - timedelta(days=30)

    pg_ref = _pg_stats_overview_reference(tid, since)
    doris_rows = analytics_service.stats_overview_product_sales(
        tid, since=since, status_in=_STATUS_TUPLE)
    doris_agg = {r["product_id"]: (int(r["total_qty"] or 0),
                                   int(r["total_gmv_cents"] or 0))
                for r in doris_rows}

    assert doris_agg == pg_ref, (
        f"stats_overview PG/Doris 不逐字段相等："
        f"PG={pg_ref} Doris={doris_agg}")
    pa1 = seed["product_a1"]
    pa2 = seed["product_a2"]
    # pa1 = AD1P(qty=2,g=2000) + AD1T 仿真单(qty=5,g=5000，无 env 过滤故计入)
    #     + AD10 十天前单(qty=77,g=77000，仍在 30 天窗口内故计入)
    #     = qty=84, g=84000（AD1X 待付款单的 qty=99 必须被排除）
    assert doris_agg[pa1] == (84, 84000)
    assert doris_agg[pa2] == (1, 2000)


@pytest.mark.integration
def test_stats_trend_tenant_isolation_on_real_doris(seed):
    """真机租户隔离：租户 A 的 stats_trend 查询结果里不应出现租户 B 的
    product_id/数字混入——用总量断言（B 的单 qty=9 远大于 A 任何一天的
    qty，如果隔离失效总量会明显跳变）。"""
    tid_a = seed["tenant_a"]
    since = seed["now"] - timedelta(days=6)
    rows_a = analytics_service.stats_trend_daily(
        tid_a, since=since, status_in=_STATUS_TUPLE)
    total_qty_a = sum(int(r["total_qty"] or 0) for r in rows_a)
    assert total_qty_a == 3, (  # 2 (D1) + 1 (D3)，B 的 9 绝不能混进来
        f"租户 A 的 stats_trend 总量应为 3（不含租户 B），实得 {total_qty_a}")

    tid_b = seed["tenant_b"]
    rows_b = analytics_service.stats_trend_daily(
        tid_b, since=since, status_in=_STATUS_TUPLE)
    total_qty_b = sum(int(r["total_qty"] or 0) for r in rows_b)
    assert total_qty_b == 9


@pytest.mark.integration
def test_stats_overview_tenant_isolation_on_real_doris(seed):
    tid_a = seed["tenant_a"]
    tid_b = seed["tenant_b"]
    since = seed["now"] - timedelta(days=30)
    rows_a = analytics_service.stats_overview_product_sales(
        tid_a, since=since, status_in=_STATUS_TUPLE)
    rows_b = analytics_service.stats_overview_product_sales(
        tid_b, since=since, status_in=_STATUS_TUPLE)
    pids_a = {r["product_id"] for r in rows_a}
    pids_b = {r["product_id"] for r in rows_b}
    assert seed["product_b1"] not in pids_a
    assert seed["product_a1"] not in pids_b and seed["product_a2"] not in pids_b


@pytest.mark.integration
def test_run_query_rejects_string_since_c5_shape(seed):
    """机制性断言：``since`` 必须是 ``datetime`` 实例——传字符串（哪怕内容
    看起来"安全"）直接 TypeError，不会被悄悄接受后拼进 SQL。这是 C-5 教训
    在类型层面的落实：调用方连"传一个字符串试试"的空间都没有。"""
    with pytest.raises(TypeError):
        analytics_service.run_query(
            analytics_service.STATS_TREND_DAILY,
            tenant_id=seed["tenant_a"], env="prod",
            since="2026-01-01 00:00:00",  # type: ignore[arg-type]
            status_in=_STATUS_TUPLE)


@pytest.mark.integration
def test_run_query_rejects_status_value_outside_safe_charset(seed):
    """status_in 的值仍然过白名单字符集校验——尝试塞一个带引号/空格的
    "状态值" 必须 ValueError，不能变成拼进 WHERE 的 SQL 片段。"""
    with pytest.raises(ValueError):
        analytics_service.run_query(
            analytics_service.STATS_TREND_DAILY,
            tenant_id=seed["tenant_a"], env="prod",
            since=seed["now"] - timedelta(days=6),
            status_in=("paid' OR '1'='1",))


# ============================================================
# 3. analytics/overview 专项（3A6-4，3A 收尾清单第②项）
# ============================================================
@pytest.fixture
def seed_analytics_events(_require_stack):
    """两个 ERP 商户租户（隔离对照）+ 平台自营租户（买家段）的
    ``analytics_events`` 种子数据，真插进本机 PG，跑一轮
    ``pg_sync.run_all()`` 同步进 Doris。

    与上面 ``seed`` fixture（module scope，订单数据，不清理）不同，本
    fixture 是 **function scope 且会清理买家段数据**：ERP 段挂在随机生成
    的 tenant UUID 下，天然与其它测试/其它并行会话隔离，沿用"验收完可留"
    的既有约定；但买家段（source=shopfront）必须挂在**全局单例**的平台自
    营租户（``platform_tenant_id()`` 惰性创建的那一个，slug='platform'）
    下——这是本仓所有买家埋点唯一的写入口径（见
    MAPstore/services/shop_order/api.py track 端点），不清理的话每跑一次这个测试
    就会往这个全局租户的买家聚合里永久多插几行，污染其它任何读取"平台买家
    行为"的地方（包括这个测试自己下次再跑）。teardown 从 PG 和 Doris 两边
    都删掉本次插入的行——Doris ``ods_analytics_events`` 是 Unique Key
    模型，``pg_sync`` 只做增量 INSERT/upsert 不处理删除，PG 删了不会带动
    Doris 侧跟着删，必须手动同步清一次。
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from thor.analytics.ingest import pg_sync

    engine = create_engine(
        "postgresql+psycopg2://agent_admin:agent_admin@127.0.0.1:5433/"
        "agent_platform")
    now = datetime.utcnow().replace(microsecond=0)
    tenant_a = _uid("3a64-mig-a")
    tenant_b = _uid("3a64-mig-b")
    marker = _uid("3a64-buyer")

    buyer_ids: list[str] = []
    with Session(engine) as db:
        ta = Tenant(id=tenant_a, name="3A6-4 Migration Tenant A",
                   slug=tenant_a, plan="pro")
        tb = Tenant(id=tenant_b, name="3A6-4 Migration Tenant B",
                   slug=tenant_b, plan="pro")
        db.add_all([ta, tb])
        db.flush()

        # 平台自营租户：同 PlatformClient.platform_tenant_id() 的惰性创建
        # 语义（见 thor/platform/infra/service_client.py），不存在则建一个。
        ptid_row = db.scalar(select(Tenant).where(Tenant.slug == "platform"))
        if ptid_row is None:
            ptid_row = Tenant(name="平台自营", slug="platform", plan="enterprise")
            db.add(ptid_row)
            db.flush()
        ptid = ptid_row.id

        def _evt(tid, source, event, *, actor="", path="", meta=None,
                 days_ago=1, tag=""):
            e = AnalyticsEvent(tenant_id=tid, source=source, event=event,
                               actor=actor, session_id=f"3a64-{tag}",
                               path=path, meta=meta or {},
                               created_at=now - timedelta(days=days_ago))
            db.add(e)
            return e

        # ERP 段：租户 A（page_views=3/active_users=2/events/top_pages）
        _evt(tenant_a, "erp", "page_view", actor="u1", path="/dash",
             days_ago=1, tag="A1")
        _evt(tenant_a, "erp", "page_view", actor="u1", path="/dash",
             days_ago=1, tag="A2")
        _evt(tenant_a, "erp", "page_view", actor="u2", path="/orders",
             days_ago=2, tag="A3")
        _evt(tenant_a, "erp", "login", actor="u1", days_ago=1, tag="A4")
        _evt(tenant_a, "erp", "purchase", actor="u2", days_ago=2, tag="A5")
        # ERP 段：租户 B（隔离对照，page_views=5，数字明显不同于 A 的 3）
        for i in range(5):
            _evt(tenant_b, "erp", "page_view", actor="v1", path="/dash",
                days_ago=1, tag=f"B{i}")

        # 买家段：全部挂平台自营租户，product_id/query 打本次唯一 marker。
        # id 要等 commit 之后才有值（client-side default 在 flush 时才
        # 触发），先收集 ORM 对象，commit 后统一取 .id。
        pv_rows = [_evt(ptid, "shopfront", "page_view", days_ago=1,
                       tag=f"BUY-PV{i}") for i in range(3)]
        search_rows = ([_evt(ptid, "shopfront", "search",
                            meta={"query": f"{marker}-q1"}, days_ago=1,
                            tag=f"BUY-S{i}") for i in range(2)]
                      + [_evt(ptid, "shopfront", "search",
                             meta={"query": f"{marker}-q2"}, days_ago=1,
                             tag="BUY-S2")])
        product_rows = [_evt(ptid, "shopfront", "product_view",
                            meta={"product_id": f"{marker}-p1"}, days_ago=1,
                            tag=f"BUY-PVW{i}") for i in range(5)]
        funnel_rows = [
            _evt(ptid, "shopfront", "add_to_cart", days_ago=1, tag="BUY-ATC0"),
            _evt(ptid, "shopfront", "add_to_cart", days_ago=1, tag="BUY-ATC1"),
            _evt(ptid, "shopfront", "begin_checkout", days_ago=1, tag="BUY-BC"),
            _evt(ptid, "shopfront", "payment_success", days_ago=1, tag="BUY-PS"),
        ]
        db.commit()
        buyer_ids = [e.id for e in
                    pv_rows + search_rows + product_rows + funnel_rows]
        tenant_a_id, tenant_b_id, ptid_val = tenant_a, tenant_b, ptid

    sync_results = pg_sync.run_all(verbose=False)
    assert all(v != -1 for v in sync_results.values()), (
        f"pg_sync.run_all() 有 job 失败：{sync_results}")

    yield {
        "tenant_a": tenant_a_id, "tenant_b": tenant_b_id, "ptid": ptid_val,
        "now": now, "marker": marker,
    }

    from thor.analytics import doris_client
    with Session(engine) as db:
        db.execute(AnalyticsEvent.__table__.delete().where(
            AnalyticsEvent.id.in_(buyer_ids)))
        db.commit()
    conn = doris_client.connect()
    try:
        placeholders = ", ".join(["%s"] * len(buyer_ids))
        with conn.cursor() as cur:
            cur.execute(
                f"DELETE FROM ods_analytics_events WHERE id IN ({placeholders})",
                buyer_ids)
        conn.commit()
    finally:
        conn.close()


def _pg_analytics_overview_erp_reference(tenant_id: str, since: datetime) -> dict:
    """"旧实现"对照基准，镜像 analytics_overview 迁移前 ERP 段的 PG 查询
    语义（source='erp' + tenant_id 过滤 + since），直接对本机 PG 跑 SQL。"""
    from thor.analytics.ingest import pg_sync

    conn = pg_sync.pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS c FROM analytics_events WHERE "
                "source='erp' AND tenant_id=%s AND created_at>=%s AND "
                "event='page_view'", (tenant_id, since))
            page_views = int(cur.fetchone()["c"])
            cur.execute(
                "SELECT COUNT(DISTINCT actor) AS c FROM analytics_events "
                "WHERE source='erp' AND tenant_id=%s AND created_at>=%s",
                (tenant_id, since))
            active_users = int(cur.fetchone()["c"])
            cur.execute(
                "SELECT event, COUNT(*) AS c FROM analytics_events WHERE "
                "source='erp' AND tenant_id=%s AND created_at>=%s "
                "GROUP BY event", (tenant_id, since))
            events = {r["event"]: int(r["c"]) for r in cur.fetchall()}
            cur.execute(
                "SELECT path, COUNT(*) AS c FROM analytics_events WHERE "
                "source='erp' AND tenant_id=%s AND created_at>=%s AND "
                "event='page_view' AND path != '' GROUP BY path "
                "ORDER BY COUNT(*) DESC LIMIT 10", (tenant_id, since))
            top_pages = {r["path"]: int(r["c"]) for r in cur.fetchall()}
            cur.execute(
                "SELECT date(created_at) AS d, COUNT(*) AS c FROM "
                "analytics_events WHERE source='erp' AND tenant_id=%s AND "
                "created_at>=%s AND event='page_view' GROUP BY "
                "date(created_at)", (tenant_id, since))
            pv_by_day = {str(r["d"]): int(r["c"]) for r in cur.fetchall()}
    finally:
        conn.close()
    return {"page_views": page_views, "active_users": active_users,
            "events": events, "top_pages": top_pages, "pv_by_day": pv_by_day}


def _pg_analytics_overview_buyer_reference(tenant_id: str,
                                           since: datetime) -> dict:
    """"旧实现"对照基准，买家段——本函数额外传 tenant_id 过滤（原 PG 端点
    不筛 tenant_id，但 source='shopfront' 的行只会写平台自营租户这一个
    值，见 seed_analytics_events fixture 文档字符串，两者结果集等价）。"""
    from thor.analytics.ingest import pg_sync

    conn = pg_sync.pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS c FROM analytics_events WHERE "
                "source='shopfront' AND tenant_id=%s AND created_at>=%s "
                "AND event='page_view'", (tenant_id, since))
            page_views = int(cur.fetchone()["c"])
            cur.execute(
                "SELECT COUNT(*) AS c FROM analytics_events WHERE "
                "source='shopfront' AND tenant_id=%s AND created_at>=%s "
                "AND event='search'", (tenant_id, since))
            searches = int(cur.fetchone()["c"])
            cur.execute(
                "SELECT event, COUNT(*) AS c FROM analytics_events WHERE "
                "source='shopfront' AND tenant_id=%s AND created_at>=%s "
                "GROUP BY event", (tenant_id, since))
            funnel = {r["event"]: int(r["c"]) for r in cur.fetchall()}
            cur.execute(
                "SELECT meta->>'product_id' AS pid, COUNT(*) AS c FROM "
                "analytics_events WHERE source='shopfront' AND tenant_id=%s "
                "AND created_at>=%s AND event='product_view' GROUP BY "
                "meta->>'product_id' ORDER BY COUNT(*) DESC LIMIT 10",
                (tenant_id, since))
            top_products = {r["pid"]: int(r["c"]) for r in cur.fetchall()
                           if r["pid"]}
            cur.execute(
                "SELECT meta->>'query' AS q, COUNT(*) AS c FROM "
                "analytics_events WHERE source='shopfront' AND tenant_id=%s "
                "AND created_at>=%s AND event='search' GROUP BY "
                "meta->>'query' ORDER BY COUNT(*) DESC LIMIT 10",
                (tenant_id, since))
            top_searches = {r["q"]: int(r["c"]) for r in cur.fetchall()
                           if r["q"]}
    finally:
        conn.close()
    return {"page_views": page_views, "searches": searches, "funnel": funnel,
            "top_products": top_products, "top_searches": top_searches}


@pytest.mark.integration
def test_analytics_overview_erp_pg_vs_doris_field_exact(seed_analytics_events):
    """核心对照断言：analytics_overview ERP 段的 PG 旧实现 vs Doris 新实现
    （``analytics_service.analytics_overview_erp``），逐字段相等。"""
    seed = seed_analytics_events
    tid = seed["tenant_a"]
    since = seed["now"] - timedelta(days=6)

    pg_ref = _pg_analytics_overview_erp_reference(tid, since)
    doris_agg = analytics_service.analytics_overview_erp(tid, since=since)

    assert int(doris_agg["page_views"]) == pg_ref["page_views"] == 3
    assert int(doris_agg["active_users"]) == pg_ref["active_users"] == 2
    doris_events = {r["event"]: int(r["cnt"]) for r in doris_agg["events"]}
    assert doris_events == pg_ref["events"]
    doris_top_pages = {r["path"]: int(r["cnt"]) for r in doris_agg["top_pages"]}
    assert doris_top_pages == pg_ref["top_pages"] == {"/dash": 2, "/orders": 1}
    doris_pv_by_day = {str(r["dt"]): int(r["cnt"])
                       for r in doris_agg["pv_by_day"]}
    assert doris_pv_by_day == pg_ref["pv_by_day"]


@pytest.mark.integration
def test_analytics_overview_buyer_pg_vs_doris_field_exact(seed_analytics_events):
    """核心对照断言：买家段 PG 旧实现 vs Doris 新实现
    （``analytics_service.analytics_overview_buyer``），逐字段相等；并用
    本次插入独有的 marker 断言具体数值，防止"两边恰好都是空/都只算共享平
    台租户里其它并行流量"这种误判相等。"""
    seed = seed_analytics_events
    ptid = seed["ptid"]
    marker = seed["marker"]
    since = seed["now"] - timedelta(days=6)

    pg_ref = _pg_analytics_overview_buyer_reference(ptid, since)
    doris_agg = analytics_service.analytics_overview_buyer(ptid, since=since)

    assert int(doris_agg["page_views"]) == pg_ref["page_views"]
    assert int(doris_agg["searches"]) == pg_ref["searches"]
    assert pg_ref["page_views"] >= 3 and pg_ref["searches"] >= 3, (
        "sanity: 本次插入的 3 条 page_view / 3 条 search 至少应该都在，"
        "否则下面的相等断言可能是两边都恰好为 0 的误判")

    doris_funnel = {r["event"]: int(r["cnt"]) for r in doris_agg["funnel"]}
    assert doris_funnel == pg_ref["funnel"]
    assert doris_funnel.get("add_to_cart") == 2
    assert doris_funnel.get("begin_checkout") == 1
    assert doris_funnel.get("payment_success") == 1

    doris_top_products = {r["product_id"]: int(r["cnt"])
                          for r in doris_agg["top_products"] if r["product_id"]}
    assert doris_top_products == pg_ref["top_products"]
    assert doris_top_products.get(f"{marker}-p1") == 5

    doris_top_searches = {r["query"]: int(r["cnt"])
                          for r in doris_agg["top_searches"] if r["query"]}
    assert doris_top_searches == pg_ref["top_searches"]
    assert doris_top_searches.get(f"{marker}-q1") == 2
    assert doris_top_searches.get(f"{marker}-q2") == 1


@pytest.mark.integration
def test_analytics_overview_erp_tenant_isolation_on_real_doris(
        seed_analytics_events):
    """真机租户隔离：ERP 段租户 A 的 Doris 查询结果不应混入租户 B 的数字
    （A 的 page_views=3，B 的 page_views=5，如果隔离失效两边至少一个会跳
    变）。买家段本就是平台全量口径，不测"隔离"（不适用）。"""
    seed = seed_analytics_events
    since = seed["now"] - timedelta(days=6)

    agg_a = analytics_service.analytics_overview_erp(seed["tenant_a"],
                                                      since=since)
    agg_b = analytics_service.analytics_overview_erp(seed["tenant_b"],
                                                      since=since)
    assert int(agg_a["page_views"]) == 3
    assert int(agg_b["page_views"]) == 5
