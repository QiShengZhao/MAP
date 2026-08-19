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
    "waffo.py",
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


def test_split_erp_routes_workflows_to_agent_service() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "AGENT_SERVICE_URL: http://agent:8000" in compose
    domain_init = (REPO_ROOT / "backend/app/domain/__init__.py").read_text()
    assert "from app.domain import version_models" not in domain_init
