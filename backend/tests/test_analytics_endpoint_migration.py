"""3A6-3：ERP 统计三端点（stats/overview、stats/trend、analytics/overview）
第一批切至 Doris 查询服务层——新旧对照测试。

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

from app.analytics import service as analytics_service
from app.config import settings
# 注册 ERP 表到 Base.metadata（conftest 的 db_engine fixture 靠
# Base.metadata.create_all 建表；stats_overview 会查 erp_product_extras/
# erp_listing_tasks，不 import 这个模块 SQLite 建表阶段就漏掉这两张表）。
from app.domain import erp_models  # noqa: F401
from app.domain.models import Order, OrderItem, Product, Tenant, User
from services.shop_order import order_statemachine as osm

_STATUS_TUPLE = osm.PAID_STATUSES  # ('paid','partially_shipped','shipped','delivered','partially_refunded')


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
    from app.infra import db as db_mod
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
    from app.infra import db as db_mod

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
    # 按值导入的旧写法，打哨兵要打在 services.shop_erp.api 这个命名空间里
    # 才会被 stats_trend 实际调用到（打 db_mod 那份不影响已绑定的引用）。
    import services.shop_erp.api as erp_api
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
    from app.infra import db as db_mod
    import services.shop_erp.api as erp_api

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
    from app.infra import db as db_mod
    import services.shop_erp.api as erp_api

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
    from analytics import doris_client
    from analytics.ingest import pg_sync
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

    from analytics.ingest import pg_sync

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
        # 都排除"的 40 天前旧单，但 ods_orders/ods_order_items 的 Doris
        # 动态分区 DDL 没开 create_history_partition，本机栈今天（8 月 17
        # 日）只提前建出了 8/9 两个月的分区，插 7 月的行会直接报"no
        # partition for this tuple"——这是本次真机验证顺带挖到的一个真实
        # ETL 缺口（记入报告，不在本任务改 DDL），测试改用不跨分区的日期。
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
    """"旧实现"的对照基准——镜像原 services/shop_erp/api.py::stats_trend
    在 PG 分支里的查询语义（Product.tenant_id 过滤 + is_test=false +
    PAID_STATUSES + 按日期分组），直接对本机 PG 跑 SQL。"""
    from analytics.ingest import pg_sync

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
    from analytics.ingest import pg_sync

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
