"""MAPstore owns the X-commerce application and its runtime assets."""

from __future__ import annotations

import ast
import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
MAPSTORE = REPO_ROOT / "MAPstore"


CANONICAL_DIRECTORIES = (
    MAPSTORE / "services",
    MAPSTORE / "static/store",
    MAPSTORE / "static/erp",
    MAPSTORE / "webfront/apps/shopfront",
    MAPSTORE / "webfront/apps/erp",
    MAPSTORE / "backend/platform_services/payment",
)

REMOVED_LEGACY_PATHS = (
    REPO_ROOT / "services",
    REPO_ROOT / "backend/app/packs/commerce",
    REPO_ROOT / "backend/app/static/store",
    REPO_ROOT / "backend/app/static/erp",
    REPO_ROOT / "webfront/apps/shopfront",
    REPO_ROOT / "webfront/apps/erp",
    REPO_ROOT / "backend/app/platform_services/payment",
)

DOMAIN_FILES = (
    "erp_models.py",
    "c4_product_model.py",
    "c5_storefront_models.py",
    "c6_ugc_models.py",
    "d3_inventory_integrity.py",
    "d4_openapi_models.py",
    "d6_data_transfer.py",
    "e1_notifications.py",
    "e2_customers.py",
    "e3_b2b.py",
    "e4_apac.py",
)

PLATFORM_SERVICE_FILES = (
    "carriers.py",
    "payout_gateway.py",
    "shop_automation.py",
    "shop_fx.py",
    "shop_mail.py",
    "shop_rma.py",
    "shop_settlement.py",
    "shop_tax.py",
    "shop_waffo_sync.py",
    "stripe_shop.py",
    "tracking17.py",
)

def _assert_canonical(path: Path) -> None:
    assert path.exists(), f"missing MAPstore source: {path}"
    assert not path.is_symlink(), f"canonical path must be real: {path}"


def test_mapstore_owns_commerce_directories() -> None:
    for canonical in CANONICAL_DIRECTORIES:
        _assert_canonical(canonical)


def test_legacy_commerce_paths_are_removed() -> None:
    for legacy in REMOVED_LEGACY_PATHS:
        assert not legacy.exists(), f"legacy commerce path must be removed: {legacy}"
        assert not legacy.is_symlink(), f"legacy commerce symlink must be removed: {legacy}"


def test_mapstore_owns_commerce_domain_and_adapter_files() -> None:
    for name in DOMAIN_FILES:
        _assert_canonical(MAPSTORE / "backend/domain" / name)
    for name in PLATFORM_SERVICE_FILES:
        _assert_canonical(MAPSTORE / "backend/platform_services" / name)
    # Pancake/Waffo 是平台共享支付基础设施，不是 Catalog/Order 的源码。
    _assert_canonical(REPO_ROOT / "thor/platform/infra/waffo.py")


def test_agent_implementation_stays_outside_mapstore() -> None:
    assert (REPO_ROOT / "thor/engine").is_dir()
    assert (REPO_ROOT / "thor/execution").is_dir()
    assert (REPO_ROOT / "thor/intelligence").is_dir()
    assert not (MAPSTORE / "thor").exists()

    dockerfile = (MAPSTORE / "services/Dockerfile.microservice").read_text(encoding="utf-8")
    # Commerce images may copy shared infrastructure from thor/ (platform/infra,
    # security, data/analytics, governance, etc.) but must never embed the
    # agent implementation (engine, execution, intelligence) or the agent
    # runtime/memory/skills top-level packages.
    for forbidden in ("thor/engine", "thor/execution", "thor/intelligence",
                      "thor/runtime", "thor/memory", "thor/skills", "thor/api"):
        assert f"COPY {forbidden}" not in dockerfile, forbidden
    assert (REPO_ROOT / "thor/Dockerfile").is_file()


def test_shop_runtime_has_no_eager_agent_implementation_imports() -> None:
    """Commerce images never embed the Agent implementation.

    The supported cross-product seam is the narrow, authenticated MCP adapter
    mounted by the commerce services; it is not a direct Agent import or HTTP
    facade embedded in the ERP runtime.
    """
    service_root = MAPSTORE / "services"
    forbidden = ("thor.engine", "thor.execution", "thor.intelligence")
    violations: list[str] = []
    for path in service_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:  # module-scope imports only; lazy monolith aliases are allowed
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            for module in modules:
                if module.startswith(forbidden):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: {module}")
    assert not violations, "eager Agent imports in MAPstore services: " + ", ".join(violations)


def test_shop_service_sources_do_not_import_sibling_implementations() -> None:
    """Each shop image must be able to omit every other shop directory."""
    violations: list[str] = []
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        owner = next(part for part in path.parts if part.startswith("shop_"))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
        for module in modules:
            parts = module.split(".")
            if len(parts) >= 3 and parts[:2] == ["MAPstore", "services"]:
                target = parts[2]
                if (target.startswith("shop_") and target != "shop_common"
                        and target != owner):
                    violations.append(
                        f"{path.relative_to(REPO_ROOT)} imports {module}")
    assert not violations, "cross-shop implementation imports: " + ", ".join(violations)


def test_shop_service_sources_have_no_dynamic_import_escape_hatches() -> None:
    """A service image must not recover an omitted sibling at runtime.

    The image deliberately copies one ``shop_*`` directory.  Dynamic imports
    (``importlib``, ``__import__`` or ``import_module``) would make that
    boundary depend on files which are not present in the image and would also
    bypass the sibling-import check above.
    """
    violations: list[str] = []
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "importlib" or alias.name.startswith("importlib."):
                        violations.append(f"{path.relative_to(REPO_ROOT)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "importlib" or (node.module or "").startswith("importlib."):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: from {node.module}")
            elif isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id in {"__import__", "import_module", "import"}:
                    violations.append(f"{path.relative_to(REPO_ROOT)}: {fn.id}()")
                elif isinstance(fn, ast.Attribute) and fn.attr in {"import_module", "__import__"}:
                    violations.append(f"{path.relative_to(REPO_ROOT)}: .{fn.attr}()")
    assert not violations, "dynamic service import escape hatch: " + ", ".join(violations)


def test_shop_service_sources_do_not_alias_domain_modules() -> None:
    """Domain module aliases are forbidden because they hide ORM ownership.

    ``_models_used`` intentionally reasons about explicit model symbols.  A
    module alias such as ``import thor.domain.models as m`` followed by
    ``m.Product`` would evade that ownership check, so reject the alias at the
    source boundary instead of adding a whitelist.
    """
    violations: list[str] = []
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "thor.domain.models" or alias.name.startswith("MAPstore.backend.domain"):
                        if alias.asname:
                            violations.append(
                                f"{path.relative_to(REPO_ROOT)}: aliased {alias.name} as {alias.asname}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "thor.domain" and any(a.name == "models" and a.asname for a in node.names):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: aliased from thor.domain")
                if module.startswith("MAPstore.backend.domain") and any(a.asname for a in node.names):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: aliased from {module}")
    assert not violations, "aliased domain module bypass: " + ", ".join(violations)


def test_microservice_dockerfile_copies_only_selected_shop_service() -> None:
    dockerfile = (MAPSTORE / "services/Dockerfile.microservice").read_text(encoding="utf-8")
    for service in ("shop_catalog", "shop_order", "shop_support"):
        assert f"FROM shop_runtime AS {service}" in dockerfile
        assert f"COPY MAPstore/services/{service} MAPstore/services/{service}" in dockerfile
    # ERP has a stricter physical boundary: filtering in the same final stage
    # would leave removed Agent source in an extractable earlier image layer.
    # The final ERP stage therefore receives a filtered tree from a separate
    # intermediate stage instead.
    assert "FROM shop_runtime AS shop_erp_source" in dockerfile
    assert "COPY MAPstore/services/shop_erp /srv/commerce-erp-source" in dockerfile
    assert "FROM shop_runtime AS shop_erp" in dockerfile
    assert ("COPY --from=shop_erp_source /srv/commerce-erp-source "
            "/srv/backend/MAPstore/services/shop_erp") in dockerfile
    for omitted in (
        "agent_dispatch.py", "agent_executor.py", "agent_runtime.py",
        "agent_tools.py", "purchase_patrol.py", "workflow_api.py",
    ):
        assert f"/srv/commerce-erp-source/{omitted}" in dockerfile
    assert "COPY MAPstore MAPstore" not in dockerfile
    assert "COPY backend backend" not in dockerfile
    assert "COPY thor/platform thor/platform" not in dockerfile
    assert "COPY MAPstore/backend MAPstore/backend" not in dockerfile
    assert "COPY MAPstore/services MAPstore/services" not in dockerfile
    assert "ARG SERVICE=" in dockerfile
    assert ("COPY MAPstore/static/store "
            "/srv/backend/MAPstore/static/store") in dockerfile


def test_shop_auth_is_stateless_and_has_no_platform_orm_dependency() -> None:
    auth = (MAPSTORE / "runtime/auth.py").read_text(encoding="utf-8")
    assert "thor.domain" not in auth
    assert "thor.api.deps" not in auth
    assert "tenant_session" not in auth
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        source = path.read_text(encoding="utf-8")
        assert "from thor.api.deps import" not in source, path


def test_default_erp_entrypoint_mounts_mcp_not_agent_facades() -> None:
    """The shipped ERP app has one optional Agent seam: internal MCP.

    Legacy workflow/source-import code may remain in an unmounted extension
    module for migration compatibility.  This test protects the production
    entrypoint instead of treating that extension as part of ecommerce.
    """
    source = (MAPSTORE / "services/shop_erp/main.py").read_text(
        encoding="utf-8")
    assert "mcp_server as erp_mcp" in source
    assert "app.include_router(erp_mcp.router)" in source
    for forbidden in (
        "workflow_api", "agent_dispatch", "agent_runtime", "agent_executor",
    ):
        assert forbidden not in source


def test_erp_frontend_does_not_mount_agent_extension() -> None:
    """The default ecommerce shell must not import or navigate to Agent UI."""
    app = (MAPSTORE / "webfront/apps/erp/src/App.tsx").read_text(
        encoding="utf-8")
    navigation = (MAPSTORE / "webfront/apps/erp/src/navigation.tsx").read_text(
        encoding="utf-8")
    assert "AgentPage" not in app
    assert "pages/agent/" not in app
    assert "agentApi" not in app
    assert 'route: "/agent' not in navigation
    assert 'permission: "erp.agent"' not in navigation


def test_erp_navigation_separates_traditional_commerce_from_extensions() -> None:
    source = (MAPSTORE / "webfront/apps/erp/src/navigation.tsx").read_text(encoding="utf-8")
    for section in ('section: "经营"', 'section: "商品"', 'section: "履约"',
                    'section: "客户"', 'section: "增长"', 'section: "自动化"'):
        assert section in source

    # Parse the route/permission pair from each nav object so a route cannot
    # accidentally be placed in the right domain with the wrong entry guard.
    entries = dict(re.findall(
        r'\{ route: "([^"]+)"[^}]*?permission: "([^"]+)"', source))
    assert entries["/logistics"] == "erp.fulfillment"
    assert entries["/orders"] == "erp.fulfillment"
    assert entries["/stock"] == "erp.inventory"
    for legacy, target in {
        "/order-operations": "/orders?tab=operations",
        "/warehouse-routing": "/logistics?tab=routing",
        "/inventory-integrity": "/stock?tab=integrity",
        "/fulfillment": "/logistics?tab=fulfillment",
        "/carriers": "/logistics?tab=carriers",
    }.items():
        assert f'"{legacy}": "{target}"' in source
        assert legacy not in entries
    # The ecommerce X application must remain independently operable.  Agent
    # automation lives behind its own application boundary and is not a route,
    # permission, or runtime dependency of the production ERP shell.
    assert "/agent" not in entries
    assert 'permission: "erp.agent"' not in source

    app = (MAPSTORE / "webfront/apps/erp/src/App.tsx").read_text(encoding="utf-8")
    assert 'path="/agent' not in app
    assert 'pages/AgentPage' not in app
    assert 'pages/agent/' not in app
    fulfillment_guard = app.split(
        '<Route element={<RoleRoute permission="erp.fulfillment" />}>', 1)[1].split(
            "</Route>", 1)[0]
    workspace_guard = app.split(
        '<Route element={<WorkspaceRoute />}>', 1)[1].split(
            "</Route>", 1)[0]
    assert 'path="/fulfillment-pda"' in fulfillment_guard
    for route in ("/logistics", "/orders", "/stock"):
        assert f'path="{route}"' in workspace_guard
    assert "canAccessErpRoute(pathname, session.role, session.isPlatformAdmin)" in app
    assert "Object.keys(ERP_LEGACY_ROUTE_COMPAT).map" in app
    assert "element={<LegacyWorkspaceRedirect />}" in app
    orders = (MAPSTORE / "webfront/apps/erp/src/pages/OrderCenterPage.tsx").read_text()
    assert 'key: "operations"' in orders and 'content: <OrderOperationsPage />' in orders
    tabs = (MAPSTORE / "webfront/apps/erp/src/components/WorkspaceTabs.tsx").read_text()
    assert "canAccessWorkspaceTab(" in tabs
    assert "if (selected && !permitted)" in tabs


def test_erp_user_facing_name_is_commerce_workspace() -> None:
    layout = (MAPSTORE / "webfront/apps/erp/src/components/Layout.tsx").read_text(encoding="utf-8")
    login = (MAPSTORE / "webfront/apps/erp/src/pages/LoginPage.tsx").read_text(encoding="utf-8")
    html = (MAPSTORE / "webfront/apps/erp/index.html").read_text(encoding="utf-8")
    # The compact sidebar renders the brand and descriptor in separate nodes.
    assert 'aria-label="MAP ERP 工作台"' in layout
    assert '"MAP"' in layout and "电商工作台</span>" in layout
    assert "MAP · 电商工作台" in login
    assert "MAP · 电商工作台" in html
    assert "MAP · ERP 工作台" not in layout + login + html


def test_split_erp_does_not_depend_on_agent_service() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    k8s = (MAPSTORE / "deploy/k8s-shop.yaml").read_text(
        encoding="utf-8")
    assert "AGENT_SERVICE_URL:" not in compose
    assert "AGENT_SERVICE_URL" not in k8s
    domain_init = (REPO_ROOT / "thor/domain/__init__.py").read_text(encoding="utf-8")
    assert "from thor.domain import version_models" not in domain_init


def test_production_trusted_hosts_include_internal_service_dns() -> None:
    """Explicit public host allow-lists must not break authenticated RPCs."""
    expected = {
        "MAPstore/services/shop_catalog/main.py": "shop-catalog",
        "MAPstore/services/shop_order/main.py": "shop-order",
        "MAPstore/services/shop_support/main.py": "shop-support",
        "MAPstore/services/shop_erp/main.py": "shop-erp",
        "thor/main.py": "thor-agent",
        "thor/platform/main.py": "api",
    }
    for relative, internal_host in expected.items():
        source = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert f'"{internal_host}"' in source, relative
