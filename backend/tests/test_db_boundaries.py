"""垂直分库的边界守卫：每个微服务只能查自己逻辑库里的表。

原理：AST 扫描每个服务目录（含其引用的 shop_common），收集从
app.domain.models 导入且实际使用的模型名，映射到 db_bindings 的表归属；
凡是落在别的逻辑库里的模型，必须出现在下方 ALLOWED_FOREIGN 白名单里。

白名单是 Phase 2 的燃尽清单：拆一处（改走 service_client RPC / 本地快照）
就从名单里删一行——名单只允许变短，新增跨库引用会让本测试直接失败。
"""
import ast
from pathlib import Path

import pytest

from thor_platform import db_bindings as bind
from thor.domain import models
from MAPstore.backend.domain import erp_models  # noqa: F401  确保 erp_* 表进入登记检查
from MAPstore.backend.domain import catalog_models  # noqa: F401
from MAPstore.backend.domain import commerce_order_models  # noqa: F401
from MAPstore.backend.domain import support_models  # noqa: F401
from MAPstore.backend.domain import order_models  # noqa: F401
from MAPstore.backend.domain import content_product_models  # noqa: F401
from MAPstore.backend.domain import order_event_models  # noqa: F401
from MAPstore.backend.domain import marketing_models  # noqa: F401
from thor.domain import models as agent_models  # noqa: F401
from MAPstore.backend.domain import c4_product_model  # noqa: F401
from MAPstore.backend.domain import c5_storefront_models  # noqa: F401
from MAPstore.backend.domain import c6_ugc_models  # noqa: F401
from MAPstore.backend.domain import d3_inventory_integrity  # noqa: F401
from thor.domain import d5_roles  # noqa: F401
from MAPstore.backend.domain import d4_openapi_models  # noqa: F401
from MAPstore.backend.domain import d6_data_transfer  # noqa: F401
from MAPstore.backend.domain import e1_notifications  # noqa: F401
from MAPstore.backend.domain import e2_customers  # noqa: F401
from MAPstore.backend.domain import e3_b2b  # noqa: F401
from MAPstore.backend.domain import e4_apac  # noqa: F401
from thor.domain import rsi_models  # noqa: F401
from thor.domain import version_models  # noqa: F401  3A0-4 版本表四张
from thor.domain import eval_models  # noqa: F401
from thor.domain import guard_models  # noqa: F401  3A0-8b guard_targets/exogenous_shocks
from thor.domain import reward_models  # noqa: F401  3B3-1
from thor.domain import annotation_models  # noqa: F401  3B5-1
from thor.domain import preference_models  # noqa: F401  3B5-3
from thor.domain import lineage_models  # noqa: F401  3A6-1
from thor.domain import optimization_models  # noqa: F401  3C0-1

_REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES = _REPO_ROOT / "MAPstore" / "services"

SERVICE_DB = {
    "shop_catalog": bind.CATALOG,
    "shop_order": bind.ORDER,
    "shop_support": bind.SUPPORT,
    "shop_common": bind.ORDER,     # order 域共享库，单独核算（见白名单注释）
    "shop_erp": bind.ERP,          # get_db_erp = get_db_for(ERP)
}

# 现存跨库引用（燃尽清单，只减不增）。
# 已拆完：catalog / support 不再直查任何外域表；platform 域（User/Tenant）
# 三个服务全部改走 platform_client。
# order / common 的商品、规格、店铺与价格读取均经 service_client RPC/DTO；
# 跨库白名单已清零。剩余条目属于 ERP 的显式双会话迁移清单。
ALLOWED_FOREIGN: dict[str, dict[str, set[str]]] = {
}

_MODEL_TABLE = {
    cls.__name__: cls.__tablename__
    for cls in models.Base.__subclasses__()
}


def test_platform_models_define_only_platform_owned_orm():
    """Platform's canonical model file may not define or re-export commerce."""
    path = _REPO_ROOT / "thor" / "domain" / "models.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defined_tables = set()
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if (isinstance(item, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "__tablename__"
                            for t in item.targets)
                    and isinstance(item.value, ast.Constant)):
                defined_tables.add(item.value.value)
    foreign = {table for table in defined_tables
               if bind.TABLE_DB.get(table, bind.PLATFORM) != bind.PLATFORM}
    assert not foreign, f"platform models defines foreign ORM: {sorted(foreign)}"
    forbidden = {"MAPstore.backend.domain", "thor.domain"}
    imported = {node.module for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module}
    assert not any(any(module == root or module.startswith(root + ".")
                       for root in forbidden) for module in imported)


def test_platform_runtime_does_not_import_service_owned_orm():
    """thor/platform runtime is transport-only at commerce/Agent boundaries."""
    root = _REPO_ROOT / "thor" / "platform"
    offenders = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module.startswith("MAPstore.backend.domain"):
                offenders.append(f"{path.relative_to(_REPO_ROOT)}:{node.lineno}")
            if node.module == "thor.domain.models":
                foreign_names = [alias.name for alias in node.names
                                 if alias.name in _MODEL_TABLE
                                 and bind.TABLE_DB.get(
                                     _MODEL_TABLE[alias.name], bind.PLATFORM)
                                 != bind.PLATFORM]
                if foreign_names:
                    offenders.append(
                        f"{path.relative_to(_REPO_ROOT)}:{node.lineno}"
                        f"({','.join(foreign_names)})")
    assert not offenders, "platform imports service ORM: " + ", ".join(offenders)


def test_agent_decision_models_are_platform_agent_owned():
    assert bind.TABLE_DB["agent_decisions"] == bind.PLATFORM
    assert bind.TABLE_DB["decision_outcomes"] == bind.PLATFORM
    assert bind.TABLE_DB["agent_trajectories"] == bind.PLATFORM


def _service_sources(svc: str) -> list[Path]:
    if svc == "shop_common":
        return [SERVICES / "shop_common.py"]
    # 递归：shop_erp 有 connectors/ 子包，只扫顶层会漏掉它的跨库引用。
    # 其余服务是平铺目录，rglob 与 glob 结果相同。
    return sorted((SERVICES / svc).rglob("*.py"))


def _models_used(path: Path) -> set[str]:
    """收集服务源码显式导入且实际使用的所有 ORM 模型类。

    不能只看 ``app.domain.models``：ERP 模型定义在 MAPstore 的 domain 模块，
    若其中一张表被错绑到 ORDER，旧扫描会完全漏掉。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.update({a.asname or a.name: a.name for a in node.names
                             if a.name in _MODEL_TABLE})
    if not imported:
        return set()
    used = {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return {original for local, original in imported.items() if local in used}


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


def test_erp_workflow_state_is_owned_by_erp():
    """ERP 编排状态不能因名称里涉及 fulfillment 就落进订单事实库。"""
    assert bind.TABLE_DB["erp_fulfillment_batches"] == bind.ERP
    assert bind.TABLE_DB["erp_fulfillment_items"] == bind.ERP
    assert bind.TABLE_DB["erp_trade_documents"] == bind.ERP
    assert "erp_trade_documents" in set(bind.tables_of(bind.ERP))


def test_erp_customer_apac_and_transfer_state_is_owned_by_erp():
    """ERP-only workflows must bootstrap in the ERP physical database.

    ProductImportRef is intentionally excluded: Catalog owns the idempotency
    authority and ERP reaches it through the Catalog import RPC.
    """
    erp_owned = {
        "data_import_batches", "data_export_jobs", "shop_site_bindings",
        "apac_carrier_routes", "customer_profiles",
        "customer_points_ledgers", "customer_store_credits",
        "customer_subscriptions", "b2b_price_tiers", "b2b_quote_requests",
        "b2b_quote_lines", "notification_providers",
        "notification_preferences", "notification_messages",
    }
    assert all(bind.TABLE_DB[name] == bind.ERP for name in erp_owned)
    assert bind.TABLE_DB["product_import_refs"] == bind.CATALOG


def test_erp_marketing_state_is_owned_by_erp():
    """ERP marketing tables must survive vertical schema bootstrap/prune."""
    erp_marketing = {
        "erp_marketing_segments", "erp_marketing_templates",
        "erp_marketing_template_revisions", "erp_marketing_campaigns",
        "erp_marketing_flows", "erp_marketing_flow_enrollments",
        "erp_marketing_deliveries", "erp_marketing_events",
        "erp_marketing_provider_feedback_receipts",
        "erp_marketing_consents", "erp_marketing_consent_history",
    }
    assert all(bind.TABLE_DB[name] == bind.ERP for name in erp_marketing)
    assert erp_marketing <= set(bind.tables_of(bind.ERP))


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
    """拆库工具全链路：按归属 bootstrap → 拷贝 → 行数校验。"""
    import os
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from thor.domain.models import Tenant
    from thor_platform.db_base import Base
    from MAPstore.backend.domain.support_models import (SupportMessage,
                                                         SupportTicket)
    from thor.scripts import split_databases as split

    src_url = f"sqlite+aiosqlite:///{tmp_path}/platform.db"
    sup_url = f"sqlite+aiosqlite:///{tmp_path}/support.db"
    monkeypatch.setenv("DATABASE_URL", src_url)
    monkeypatch.setenv("SUPPORT_DATABASE_URL", sup_url)
    monkeypatch.delenv("CATALOG_DATABASE_URL", raising=False)
    monkeypatch.delenv("ORDER_DATABASE_URL", raising=False)

    src = create_async_engine(src_url)
    sup = create_async_engine(sup_url)
    try:
        # The source is the legacy monolith; only the destination uses the
        # owned-schema bootstrap.  (Isolation is covered by the five-db test.)
        async with src.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        await split._bootstrap(sup_url, bind.SUPPORT)
        async with async_sessionmaker(src)() as s:
            s.add(SupportTicket(tenant_id="t1", subject="拆库前的工单",
                                status="open", messages=[]))
            s.add(SupportMessage(tenant_id="t1", ticket_id="tk",
                                 author_kind="customer", body="hello"))
            s.add(Tenant(name="留在源库", slug="stay"))
            await s.commit()

        assert await split._copy(force=False) == 0
        assert await split._verify() == 0

        async with async_sessionmaker(sup)() as s:
            rows = (await s.scalars(select(SupportTicket))).all()
            assert [t.subject for t in rows] == ["拆库前的工单"]
            assert (await s.scalar(text("SELECT COUNT(*) FROM support_tickets"))) == 1
    finally:
        await src.dispose()
        await sup.dispose()


async def test_owned_bootstrap_isolated_and_idempotent(tmp_path):
    """Each physical DB gets only owned tables, constraints, and indexes."""
    from sqlalchemy import inspect
    from sqlalchemy.ext.asyncio import create_async_engine
    from thor.scripts import split_databases as split

    metadata_tables = set(split.Base.metadata.tables)
    for domain in bind.LOGICAL_DBS:
        assert set(bind.tables_of(domain)) <= metadata_tables, domain
    catalog_order = [t.name for t in split.Base.metadata.sorted_tables
                     if t.name in set(bind.tables_of(bind.CATALOG))]
    if {"products", "product_variants"} <= set(catalog_order):
        assert catalog_order.index("products") < catalog_order.index("product_variants")
    for domain in bind.LOGICAL_DBS:
        url = f"sqlite+aiosqlite:///{tmp_path}/{domain}.db"
        await split._bootstrap(url, domain)
        await split._bootstrap(url, domain)  # rerun must be harmless
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                actual = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
                expected = {n for n in bind.tables_of(domain) if n in metadata_tables}
                assert actual == expected, (domain, actual - expected, expected - actual)

                def details(c):
                    ix = {i["name"] for n in expected
                          for i in inspect(c).get_indexes(n)}
                    fks = {(n, fk["referred_table"])
                           for n in expected for fk in inspect(c).get_foreign_keys(n)}
                    return ix, fks

                indexes, fks = await conn.run_sync(details)
                expected_indexes = {i.name for n in expected
                                    for i in split.Base.metadata.tables[n].indexes
                                    if i.name}
                assert expected_indexes <= indexes
                assert all(bind.TABLE_DB.get(ref) == domain for _, ref in fks)
        finally:
            await engine.dispose()


def test_erp_outbox_and_audit_bound_to_erp():
    """ERP outbox/audit belong to the independent ERP physical database."""
    assert bind.TABLE_DB["erp_outbox_events"] == bind.ERP
    assert bind.TABLE_DB["erp_audit_events"] == bind.ERP


def test_shop_erp_routes_bound_to_erp_session():
    """shop_erp routes must bind get_db_erp (ERP session), not platform.

    单库部署下 get_db_erp 与 get_db 落到同一个物理连接，行为不变；一旦拆开
    CATALOG_DATABASE_URL，残留的平台会话会让 ERP 路由静默跨库断链，这里直接
    检查每个路由解析后的依赖对象，防回归。
    """
    from thor_platform import db as db_mod
    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp.mcp_server import router as erp_mcp_router

    assert erp_api.get_db_erp is not None
    assert db_mod.session_maker("erp") is not None
    bad: set[str] = set()
    bound = 0
    for route in [*erp_api.router.routes, *erp_mcp_router.routes]:
        dependant = getattr(route, "dependant", None)
        deps = dependant.dependencies if dependant else []
        for dep in deps:
            name = getattr(dep.call, "__name__", "")
            if not name.startswith("get_db"):
                continue
            if name == "get_db_erp":
                bound += 1
            else:
                bad.add(f"{route.path}: {name}")
    assert bound, "shop_erp 没有任何路由绑定 get_db_erp（分库灰度会静默断链）"
    assert not bad, f"shop_erp 路由仍绑平台会话：{sorted(bad)}"


def _dependant_calls(dependant):
    """Flatten FastAPI's dependency tree for route-boundary assertions."""
    if dependant is None:
        return []
    calls = [getattr(dependant, "call", None)]
    for child in getattr(dependant, "dependencies", ()):  # pragma: no branch
        calls.extend(_dependant_calls(child))
    return calls


def test_catalog_internal_routes_use_catalog_session_only():
    """Every Catalog service-internal route must use its CATALOG session.

    This checks the actual FastAPI dependency graph, not just a module-level
    constant: a route accidentally adding ``get_db``/``get_db_erp`` would fail
    before it could touch another physical database.
    """
    from thor_platform import db as db_mod
    from MAPstore.services.shop_catalog import internal_api

    assert internal_api.get_db.__name__ == "get_db_catalog"
    for route in internal_api.router.routes:
        calls = _dependant_calls(getattr(route, "dependant", None))
        assert internal_api.get_db in calls, f"{route.path} 未绑定 CATALOG session"
        bad = [getattr(call, "__name__", repr(call)) for call in calls
               if call is not None and call is not internal_api.get_db
               and getattr(call, "__name__", "").startswith("get_db")]
        assert not bad, f"{route.path} 绑定了非 Catalog session: {bad}"
    # The dependency's closure is the same implementation used by db.py and
    # resolves CATALOG on every request (so tests can swap session makers).
    assert db_mod.get_db_for is not None


async def test_catalog_bootstrap_has_no_order_or_erp_tables(tmp_path):
    """Five independent SQLite bootstraps keep Catalog physically isolated."""
    from sqlalchemy import inspect
    from sqlalchemy.ext.asyncio import create_async_engine
    from thor.scripts import split_databases as split

    engines = {}
    try:
        for domain in bind.LOGICAL_DBS:
            url = f"sqlite+aiosqlite:///{tmp_path}/{domain}.db"
            await split._bootstrap(url, domain)
            engines[domain] = create_async_engine(url)

        async with engines[bind.CATALOG].connect() as conn:
            catalog_tables = await conn.run_sync(
                lambda c: set(inspect(c).get_table_names()))
        async with engines[bind.ORDER].connect() as conn:
            order_tables = await conn.run_sync(
                lambda c: set(inspect(c).get_table_names()))
        async with engines[bind.ERP].connect() as conn:
            erp_tables = await conn.run_sync(
                lambda c: set(inspect(c).get_table_names()))

        assert {"products", "product_variants", "shop_categories"} <= catalog_tables
        assert "orders" not in catalog_tables
        assert "erp_warehouses" not in catalog_tables
        assert "products" not in order_tables
        assert "product_variants" not in order_tables
        assert "products" not in erp_tables
        assert "product_variants" not in erp_tables
    finally:
        for engine in engines.values():
            await engine.dispose()


@pytest.mark.parametrize("domain,setting", [
    (bind.CATALOG, "CATALOG_DATABASE_URL"),
    (bind.ORDER, "ORDER_DATABASE_URL"),
    (bind.SUPPORT, "SUPPORT_DATABASE_URL"),
    (bind.ERP, "ERP_DATABASE_URL"),
])
def test_missing_domain_url_fails_closed(monkeypatch, domain, setting):
    """A missing split URL may never silently route to platform DB."""
    from thor_platform.config import settings
    from thor_platform import db

    monkeypatch.setattr(settings, setting, "")
    monkeypatch.setattr(settings, "DB_ALLOW_SHARED_FALLBACK", False)
    with pytest.raises(RuntimeError, match=f"{setting} is required"):
        db.url_of(domain)


def test_shop_erp_has_no_dynamic_orm_escape_hatch():
    """ERP migration cannot hide foreign ORM imports behind dynamic lookup."""
    forbidden_imports = {"importlib", "import_module"}
    foreign_model_names = {
        name for name, table in _MODEL_TABLE.items()
        if bind.TABLE_DB.get(table, bind.PLATFORM) != bind.ERP
    }
    violations = []
    for path in sorted((SERVICES / "shop_erp").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in foreign_model_names:
                violations.append(f"{path}: foreign ORM symbol {node.id}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name == "model_type":
                violations.append(f"{path}: model_type")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "importlib":
                        violations.append(f"{path}: import importlib")
                    if alias.name == "thor.domain.models":
                        violations.append(
                            f"{path}: import thor.domain.models (module alias bypass)")
            if isinstance(node, ast.ImportFrom) and node.module == "importlib":
                violations.append(f"{path}: from importlib import ...")
            if isinstance(node, ast.ImportFrom) \
                    and node.module == "thor.domain.models":
                violations.append(
                    f"{path}: direct app.domain.models import")
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in {"__import__", "import_module"}:
                    violations.append(f"{path}: {func.id}()")
                if isinstance(func, ast.Attribute) and func.attr == "import_module":
                    violations.append(f"{path}: .import_module()")
    assert not violations, "ERP dynamic ORM/import bypass detected: " + "; ".join(violations)
