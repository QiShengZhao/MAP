"""垂直分库的边界守卫：每个微服务只能查自己逻辑库里的表。

原理：AST 扫描每个服务目录（含其引用的 shop_common），收集从
app.domain.models 导入且实际使用的模型名，映射到 db_bindings 的表归属；
凡是落在别的逻辑库里的模型，必须出现在下方 ALLOWED_FOREIGN 白名单里。

白名单是 Phase 2 的燃尽清单：拆一处（改走 service_client RPC / 本地快照）
就从名单里删一行——名单只允许变短，新增跨库引用会让本测试直接失败。
"""
import ast
from pathlib import Path

from app.infra import db_bindings as bind
from app.domain import models
from MAPstore.backend.domain import erp_models  # noqa: F401  确保 erp_* 表进入登记检查
from MAPstore.backend.domain import c4_product_model  # noqa: F401
from MAPstore.backend.domain import c5_storefront_models  # noqa: F401
from MAPstore.backend.domain import c6_ugc_models  # noqa: F401
from MAPstore.backend.domain import d3_inventory_integrity  # noqa: F401
from app.domain import d5_roles  # noqa: F401
from MAPstore.backend.domain import d4_openapi_models  # noqa: F401
from MAPstore.backend.domain import d6_data_transfer  # noqa: F401
from MAPstore.backend.domain import e1_notifications  # noqa: F401
from MAPstore.backend.domain import e2_customers  # noqa: F401
from MAPstore.backend.domain import e3_b2b  # noqa: F401
from MAPstore.backend.domain import e4_apac  # noqa: F401
from app.domain import rsi_models  # noqa: F401
from app.domain import version_models  # noqa: F401  3A0-4 版本表四张
from app.domain import eval_models  # noqa: F401
from app.domain import guard_models  # noqa: F401  3A0-8b guard_targets/exogenous_shocks
from app.domain import reward_models  # noqa: F401  3B3-1
from app.domain import annotation_models  # noqa: F401  3B5-1
from app.domain import preference_models  # noqa: F401  3B5-3
from app.domain import lineage_models  # noqa: F401  3A6-1
from app.domain import optimization_models  # noqa: F401  3C0-1

_REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES = _REPO_ROOT / "MAPstore" / "services"

SERVICE_DB = {
    "shop_catalog": bind.CATALOG,
    "shop_order": bind.ORDER,
    "shop_support": bind.SUPPORT,
    "shop_common": bind.ORDER,     # order 域共享库，单独核算（见白名单注释）
    "shop_erp": bind.CATALOG,      # get_db_erp = get_db_for(CATALOG)
}

# 现存跨库引用（燃尽清单，只减不增）。
# 已拆完：catalog / support 不再直查任何外域表；platform 域（User/Tenant）
# 三个服务全部改走 platform_client。
# 剩最后一块：order 域的下单/试算/ai-chat 仍直查 catalog 的商品表——拆完
# 库存 reserve/release RPC 前，ORDER_DATABASE_URL 必须与 CATALOG 同库部署。
# shop_common 是 order 域共享库，按 ORDER 归属单独核算。
ALLOWED_FOREIGN: dict[str, dict[str, set[str]]] = {
    "shop_order": {
        bind.CATALOG: {"Product", "ProductVariant", "ProductReview",
                       "ShopCategory"},
    },
    "shop_common": {
        # 报价行的价格/重量/库存 + 分区定价/汇率折算
        bind.CATALOG: {"Product", "ProductVariant", "ProductZonePrice",
                       "FxRate"},
        # SellerShop：店铺门面（platform 域新表，2026-08-09 多商家改造引入）。
        # shop_common 仅做平台默认店铺惰性初始化与 shop 参数解析，
        # 待入驻审核落平台管理端后随 RPC 收敛，从白名单移除。
        bind.PLATFORM: {"SellerShop"},
    },
    # shop_erp 是本轮（2026-08-13）新纳入核算的服务。此前它不在 SERVICE_DB 里，
    # 于是「表绑 PLATFORM、却由 ERP 的 CATALOG 会话写」这类错绑一个都测不出来
    # ——agent_decisions 就是这么漏过去的（已改绑 CATALOG）。
    # 下面是纳入当天的实际引用，作为燃尽基线：存量不炸，但**新增必红**。
    "shop_erp": {
        # 商家后台要看订单/履约/售后/分账，经 session_for(ORDER) 显式跨库读。
        # 这些是设计内的双会话访问，随 order 域 RPC 化逐条收敛。
        # ShipmentItem 不是新增的债：它与 Shipment 同一条写入路径——ship_batch
        # 在**同一个事务**里写运单、写运单明细、扣库存，三者拆开就会出现
        # 「运单建了、明细没写」这类对不上的账。收敛时必须与 Shipment 一起走。
        bind.ORDER: {"AnalyticsEvent", "Order", "OrderItem", "RefundRequest",
                     "SellerLedgerEntry", "SellerPayout", "Shipment",
                     "ShipmentItem", "ShopCoupon", "ShopPromoRule",
                     "TrackingEvent"},
        # UsageRecord / EvalCaseRecord：这两张表在平台侧有真实读方
        #   （/v1/usage/summary、平台仪表盘、billing_reporter、批次 F 评测集），
        #   所以**不能**像 agent_decisions 那样改绑 CATALOG——那会把平台侧的读
        #   断掉。改的是写方：erp_ai._record_token_usage 与
        #   api._capture_rejection_eval_case 现在都自开 session_for(PLATFORM)。
        #   AST 分不出会话，故仍列在此处；性质与上面 ORDER 那批相同，是显式
        #   跨库访问而非错绑。
        # User / SellerShop：platform 域实体，应随 platform_client 收敛
        #   （shop_common 也在燃尽同一条），这两项才是真正待清的。
        # EvalCaseRecord 已燃尽（3B0-2：捕获写移入
        # agent.intelligence.eval_registry.capture，api.py 不再直接 import）。
        bind.PLATFORM: {"SellerShop", "UsageRecord", "User"},
    },
}

_MODEL_TABLE = {
    cls.__name__: cls.__tablename__
    for cls in models.Base.__subclasses__()
}


def _service_sources(svc: str) -> list[Path]:
    if svc == "shop_common":
        return [SERVICES / "shop_common.py"]
    # 递归：shop_erp 有 connectors/ 子包，只扫顶层会漏掉它的跨库引用。
    # 其余服务是平铺目录，rglob 与 glob 结果相同。
    return sorted((SERVICES / svc).rglob("*.py"))


def _models_used(path: Path) -> set[str]:
    """该文件从 app.domain.models 导入并真正使用的模型类名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.domain.models":
            imported |= {a.asname or a.name for a in node.names
                         if a.name in _MODEL_TABLE}
    if not imported:
        return set()
    used = {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return imported & used


def _foreign_usage(svc: str) -> dict[str, set[str]]:
    home = SERVICE_DB[svc]
    out: dict[str, set[str]] = {}
    for f in _service_sources(svc):
        for name in _models_used(f):
            db = bind.TABLE_DB.get(_MODEL_TABLE[name], bind.PLATFORM)
            if db != home:
                out.setdefault(db, set()).add(name)
    return out


def test_every_table_is_registered():
    """新表必须显式登记归属；漏登会静默落到 platform，等于边界失守。"""
    missing = [t for t in _MODEL_TABLE.values() if t not in bind.TABLE_DB]
    assert not missing, (
        f"表未在 db_bindings.TABLE_DB 登记归属：{sorted(missing)}")


def test_registry_has_no_stale_tables():
    stale = [t for t in bind.TABLE_DB if t not in _MODEL_TABLE.values()]
    assert not stale, f"db_bindings 登记了不存在的表：{sorted(stale)}"


def test_services_do_not_grow_new_cross_db_references():
    """跨库引用只允许出现在白名单里；拆掉一处就从白名单删一行。"""
    for svc in SERVICE_DB:
        actual = _foreign_usage(svc)
        allowed = ALLOWED_FOREIGN.get(svc, {})
        for db, names in actual.items():
            extra = names - allowed.get(db, set())
            assert not extra, (
                f"{svc} 新增了对 {db} 库的直接引用：{sorted(extra)}；"
                f"跨库数据请走 app/infra/service_client.py（RPC/快照），"
                f"不要直接 select 别的服务的表")


def test_whitelist_shrinks_with_reality():
    """白名单里已经不存在的引用要及时删掉，保持燃尽清单真实。"""
    for svc in SERVICE_DB:
        actual = _foreign_usage(svc)
        for db, names in ALLOWED_FOREIGN.get(svc, {}).items():
            gone = names - actual.get(db, set())
            assert not gone, (
                f"{svc} 已不再直接引用 {db} 库的 {sorted(gone)}，"
                f"请从 ALLOWED_FOREIGN 中移除（白名单只能变短）")


async def test_split_script_end_to_end(tmp_path, monkeypatch):
    """拆库工具全链路：建表 → 拷贝归属表 → 行数校验（sqlite 文件模拟四库）。"""
    import os
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.domain import models as m
    from scripts import split_databases as split

    src_url = f"sqlite+aiosqlite:///{tmp_path}/platform.db"
    sup_url = f"sqlite+aiosqlite:///{tmp_path}/support.db"
    monkeypatch.setenv("DATABASE_URL", src_url)
    monkeypatch.setenv("SUPPORT_DATABASE_URL", sup_url)
    monkeypatch.delenv("CATALOG_DATABASE_URL", raising=False)
    monkeypatch.delenv("ORDER_DATABASE_URL", raising=False)

    src = create_async_engine(src_url)
    sup = create_async_engine(sup_url)
    try:
        # 源库有数据；目标库只有表结构（生产由 alembic 建，这里等价 create_all）
        async with src.begin() as c:
            await c.run_sync(m.Base.metadata.create_all)
        async with sup.begin() as c:
            await c.run_sync(m.Base.metadata.create_all)
        async with async_sessionmaker(src)() as s:
            s.add(m.SupportTicket(tenant_id="t1", subject="拆库前的工单",
                                  status="open", messages=[]))
            s.add(m.SupportMessage(tenant_id="t1", ticket_id="tk",
                                   author_kind="customer", body="hello"))
            s.add(m.Tenant(name="留在源库", slug="stay"))
            await s.commit()

        assert await split._copy(force=False) == 0
        assert await split._verify() == 0

        async with async_sessionmaker(sup)() as s:
            rows = (await s.scalars(select(m.SupportTicket))).all()
            assert [t.subject for t in rows] == ["拆库前的工单"]
            # 非本域的表存在但为空（tenants 归 platform，不搬）
            assert (await s.scalar(text("SELECT COUNT(*) FROM tenants"))) == 0
    finally:
        await src.dispose()
        await sup.dispose()


def test_erp_outbox_and_audit_bound_to_catalog():
    """ERP outbox/audit 随 ERP 域写方入库（拆分前回落到同一物理库，行为不变）。"""
    assert bind.TABLE_DB["erp_outbox_events"] == bind.CATALOG
    assert bind.TABLE_DB["erp_audit_events"] == bind.CATALOG


def test_shop_erp_routes_bound_to_catalog_session():
    """shop_erp 路由必须全部绑定 get_db_erp（CATALOG 会话），不得残留平台会话。

    单库部署下 get_db_erp 与 get_db 落到同一个物理连接，行为不变；一旦拆开
    CATALOG_DATABASE_URL，残留的平台会话会让 ERP 路由静默跨库断链，这里直接
    检查每个路由解析后的依赖对象，防回归。
    """
    from app.infra import db as db_mod
    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp.mcp_server import router as erp_mcp_router

    assert erp_api.get_db_erp is not None
    assert db_mod.session_maker("catalog") is not None
    bad: set[str] = set()
    bound = 0
    for route in [*erp_api.router.routes, *erp_mcp_router.routes]:
        dependant = getattr(route, "dependant", None)
        deps = dependant.dependencies if dependant else []
        for dep in deps:
            name = getattr(dep.call, "__name__", "")
            if not name.startswith("get_db"):
                continue
            if name == "get_db_catalog":
                bound += 1
            else:
                bad.add(f"{route.path}: {name}")
    assert bound, "shop_erp 没有任何路由绑定 get_db_erp（分库灰度会静默断链）"
    assert not bad, f"shop_erp 路由仍绑平台会话：{sorted(bad)}"
