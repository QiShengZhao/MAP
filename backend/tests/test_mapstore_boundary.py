"""MAPstore owns the X-commerce application and its runtime assets."""

from __future__ import annotations

import ast
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
MAPSTORE = REPO_ROOT / "MAPstore"


CANONICAL_DIRECTORIES = (
    MAPSTORE / "services",
    MAPSTORE / "packs/commerce",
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
    _assert_canonical(REPO_ROOT / "backend/app/infra/waffo.py")


def test_agent_implementation_stays_outside_mapstore() -> None:
    assert (REPO_ROOT / "agent/engine").is_dir()
    assert (REPO_ROOT / "agent/execution").is_dir()
    assert (REPO_ROOT / "agent/intelligence").is_dir()
    assert not (MAPSTORE / "agent").exists()

    dockerfile = (MAPSTORE / "services/Dockerfile.microservice").read_text()
    assert "COPY agent" not in dockerfile
    assert (REPO_ROOT / "agent/Dockerfile").is_file()


def test_shop_runtime_has_no_eager_agent_implementation_imports() -> None:
    """Commerce processes may call Agent over HTTP, but cannot embed it."""
    service_root = MAPSTORE / "services"
    forbidden = ("agent", "agent.engine", "agent.execution", "agent.intelligence")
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
                if module == forbidden[0] or module.startswith(forbidden):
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
    module alias such as ``import app.domain.models as m`` followed by
    ``m.Product`` would evade that ownership check, so reject the alias at the
    source boundary instead of adding a whitelist.
    """
    violations: list[str] = []
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "app.domain.models" or alias.name.startswith("MAPstore.backend.domain"):
                        if alias.asname:
                            violations.append(
                                f"{path.relative_to(REPO_ROOT)}: aliased {alias.name} as {alias.asname}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "app.domain" and any(a.name == "models" and a.asname for a in node.names):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: aliased from app.domain")
                if module.startswith("MAPstore.backend.domain") and any(a.asname for a in node.names):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: aliased from {module}")
    assert not violations, "aliased domain module bypass: " + ", ".join(violations)


def test_microservice_dockerfile_copies_only_selected_shop_service() -> None:
    dockerfile = (MAPSTORE / "services/Dockerfile.microservice").read_text()
    for service in ("shop_catalog", "shop_order", "shop_support", "shop_erp"):
        assert f"FROM shop_runtime AS {service}" in dockerfile
        assert f"COPY MAPstore/services/{service} MAPstore/services/{service}" in dockerfile
    assert "COPY MAPstore MAPstore" not in dockerfile
    assert "COPY backend backend" not in dockerfile
    assert "COPY backend/app backend/app" not in dockerfile
    assert "COPY MAPstore/backend MAPstore/backend" not in dockerfile
    assert "COPY MAPstore/services MAPstore/services" not in dockerfile
    assert "ARG SERVICE=" in dockerfile
    assert ("COPY MAPstore/static/store "
            "/srv/backend/MAPstore/static/store") in dockerfile


def test_shop_auth_is_stateless_and_has_no_platform_orm_dependency() -> None:
    auth = (MAPSTORE / "runtime/auth.py").read_text(encoding="utf-8")
    assert "app.domain" not in auth
    assert "app.api.deps" not in auth
    assert "tenant_session" not in auth
    for path in (MAPSTORE / "services").glob("shop_*/**/*.py"):
        source = path.read_text(encoding="utf-8")
        assert "from app.api.deps import" not in source, path


def test_erp_workflow_facade_has_no_platform_local_fallback() -> None:
    source = (MAPSTORE / "services/shop_erp/workflow_api.py").read_text()
    assert "app.api.routes_workflow" not in source
    assert "from app.api" not in source
    assert "AGENT_SERVICE_URL is required" in source


def test_erp_agent_page_has_no_platform_control_surface() -> None:
    """ERP only exposes merchant automation; platform controls live elsewhere."""
    source = (MAPSTORE / "webfront/apps/erp/src/pages/AgentPage.tsx").read_text()
    assert "./agent/platform/" not in source
    for label in ("MCP", "沙箱", "平台运维能力", "策略 / Agents / 技能"):
        assert label not in source


def test_erp_navigation_separates_traditional_commerce_from_extensions() -> None:
    source = (MAPSTORE / "webfront/apps/erp/src/navigation.tsx").read_text()
    for section in ('section: "经营"', 'section: "履约"', 'section: "客户"',
                    'section: "渠道"', 'section: "扩展"'):
        assert section in source
    assert 'label: "自动化任务", section: "扩展"' in source
    assert 'label: "数据资产（只读）", section: "扩展"' in source


def test_erp_user_facing_name_is_commerce_workspace() -> None:
    layout = (MAPSTORE / "webfront/apps/erp/src/components/Layout.tsx").read_text()
    login = (MAPSTORE / "webfront/apps/erp/src/pages/LoginPage.tsx").read_text()
    html = (MAPSTORE / "webfront/apps/erp/index.html").read_text()
    assert "MAP · 电商工作台" in layout
    assert "MAP · 电商工作台" in login
    assert "MAP · 电商工作台" in html
    assert "MAP · ERP 工作台" not in layout + login + html


def test_split_erp_does_not_depend_on_agent_service() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    k8s = (REPO_ROOT / "backend/deploy/k8s-shop.yaml").read_text(
        encoding="utf-8")
    assert "AGENT_SERVICE_URL:" not in compose
    assert "AGENT_SERVICE_URL" not in k8s
    domain_init = (REPO_ROOT / "backend/app/domain/__init__.py").read_text()
    assert "from app.domain import version_models" not in domain_init


def test_production_trusted_hosts_include_internal_service_dns() -> None:
    """Explicit public host allow-lists must not break authenticated RPCs."""
    expected = {
        "MAPstore/services/shop_catalog/main.py": "shop-catalog",
        "MAPstore/services/shop_order/main.py": "shop-order",
        "MAPstore/services/shop_support/main.py": "shop-support",
        "MAPstore/services/shop_erp/main.py": "shop-erp",
        "agent/main.py": "agent",
        "backend/app/main.py": "api",
    }
    for relative, internal_host in expected.items():
        source = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert f'"{internal_host}"' in source, relative
