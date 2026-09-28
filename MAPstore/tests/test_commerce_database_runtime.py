import ast
import importlib
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from MAPstore.core.db_bindings import CATALOG, ERP, ORDER, SUPPORT

ROOT = Path(__file__).resolve().parents[2]


def test_commerce_domain_url_is_required_even_when_thor_database_url_exists(monkeypatch):
    from MAPstore.core.database import url_of

    monkeypatch.delenv("SUPPORT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://thor/db")

    with pytest.raises(RuntimeError, match="SUPPORT_DATABASE_URL is required"):
        url_of(SUPPORT)


@pytest.mark.parametrize(
    ("domain", "setting"),
    [(CATALOG, "CATALOG_DATABASE_URL"),
     (ORDER, "ORDER_DATABASE_URL"),
     (SUPPORT, "SUPPORT_DATABASE_URL"),
     (ERP, "ERP_DATABASE_URL")],
)
def test_commerce_domain_url_uses_only_its_own_setting(monkeypatch, domain, setting):
    from MAPstore.core.database import url_of

    expected = f"postgresql+asyncpg://{domain}/{domain}"
    monkeypatch.setenv(setting, expected)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://thor/platform")

    assert url_of(domain) == expected


def test_commerce_database_router_rejects_non_commerce_domains():
    from MAPstore.core.database import url_of

    with pytest.raises(ValueError, match="unknown Commerce database"):
        url_of("platform")


def test_order_service_sessions_import_only_commerce_database_router():
    targets = [
        *((ROOT / "MAPstore/services/shop_order").rglob("*.py")),
        ROOT / "MAPstore/backend/platform_services/payment/channels.py",
    ]
    violations = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.ImportFrom) and
                    (node.module == "thor.core.db" or
                     (node.module == "thor.core" and
                      any(alias.name == "db" for alias in node.names)))):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.Import):
                if any(alias.name == "thor.core.db" for alias in node.names):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert not violations, "Order still imports Thor database router: " + ", ".join(violations)


def test_catalog_service_sessions_import_only_commerce_database_router():
    targets = [ROOT / "MAPstore/services/shop_catalog" ]
    violations = []
    for target in targets:
        for path in target.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.ImportFrom) and
                        (node.module == "thor.core.db" or
                         (node.module == "thor.core" and
                          any(alias.name == "db" for alias in node.names)))):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
                elif isinstance(node, ast.Import) and any(
                        alias.name == "thor.core.db" for alias in node.names):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert not violations, "Catalog still imports Thor database router: " + ", ".join(violations)


def test_commerce_shared_helper_and_translation_script_use_owned_database_router():
    paths = [ROOT / "MAPstore/services/shop_common.py",
             ROOT / "MAPstore/scripts/apply_catalog_translations.py"]
    violations = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "thor.core.db":
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.Import) and any(
                    alias.name == "thor.core.db" for alias in node.names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, "Commerce still imports Thor DB runtime: " + ", ".join(violations)


def test_erp_service_sessions_import_only_commerce_database_router():
    target = ROOT / "MAPstore/services/shop_erp"
    violations = []
    for path in target.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.ImportFrom) and
                    (node.module == "thor.core.db" or
                     (node.module == "thor.core" and
                      any(alias.name == "db" for alias in node.names)))):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.Import) and any(
                    alias.name == "thor.core.db" for alias in node.names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert not violations, "ERP still imports Thor database router: " + ", ".join(violations)


@pytest.mark.asyncio
async def test_db_dependency_uses_verified_service_state_not_request_header(monkeypatch):
    from MAPstore.core import database

    monkeypatch.setenv("SUPPORT_DATABASE_URL", "postgresql+asyncpg://support/db")
    statements = []

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, statement, params=None):
            statements.append((str(statement), params or {}))

    class SessionContext:
        async def __aenter__(self):
            return FakeSession()

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(database, "session_maker",
                        lambda _domain: lambda: SessionContext())
    request = Request({
        "type": "http", "method": "GET", "path": "/internal/support",
        "headers": [(b"x-internal-token", b"untrusted")],
        "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })
    request.state.tenant_id = ""

    dependency = database.get_db_for(SUPPORT)(request)
    await dependency.__anext__()
    assert not any("app.is_service" in statement for statement, _ in statements)
    assert any("app.tenant_id" in statement and params.get("tid") == ""
               for statement, params in statements)
    await dependency.aclose()


@pytest.mark.asyncio
async def test_db_dependency_sets_service_context_only_after_verified_marker(monkeypatch):
    from MAPstore.core import database

    monkeypatch.setenv("SUPPORT_DATABASE_URL", "postgresql+asyncpg://support/db")
    statements = []

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, statement, params=None):
            statements.append((str(statement), params or {}))

    class SessionContext:
        async def __aenter__(self):
            return FakeSession()

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(database, "session_maker",
                        lambda _domain: lambda: SessionContext())
    request = Request({
        "type": "http", "method": "GET", "path": "/internal/support",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })
    request.state.tenant_id = ""
    request.state.commerce_service_context = True

    dependency = database.get_db_for(SUPPORT)(request)
    await dependency.__anext__()
    assert any("app.is_service" in statement for statement, _ in statements)
    await dependency.aclose()


@pytest.mark.asyncio
async def test_readiness_uses_owned_database_and_can_release_its_engine(monkeypatch):
    from MAPstore.core.database import (
        check_database_readiness, dispose_engines)

    monkeypatch.setenv("SUPPORT_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://thor/platform")

    assert await check_database_readiness(SUPPORT) == {"ok": True}
    await dispose_engines(SUPPORT)


@pytest.mark.asyncio
async def test_platform_mapping_write_context_uses_fixed_catalog_role():
    from MAPstore.core.database import set_platform_mapping_write_context

    statements = []

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, statement, params=None):
            statements.append((str(statement), params or {}))

    await set_platform_mapping_write_context(FakeSession(), "platform-tenant")
    assert statements == [
        ("SET LOCAL ROLE catalog_platform_mapping_runtime", {}),
        ("SELECT set_config('app.tenant_id', :tid, false)",
         {"tid": "platform-tenant"}),
    ]


def test_support_internal_auth_marks_service_context_only_after_valid_token(monkeypatch):
    from MAPstore.services.shop_support.internal_api import verify_internal
    from MAPstore.core.config import settings

    monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", "support-internal-test-token")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "support-internal-test-token")
    request = Request({
        "type": "http", "method": "POST", "path": "/internal/support",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })

    with pytest.raises(HTTPException):
        verify_internal(request, "invalid")
    assert not getattr(request.state, "commerce_service_context", False)

    verify_internal(request, "support-internal-test-token")
    assert request.state.commerce_service_context is True


@pytest.mark.parametrize(
    "module_name",
    ["MAPstore.services.shop_order.internal_api",
     "MAPstore.services.shop_order.erp_internal_api",
     "MAPstore.services.shop_order.platform_admin_api"],
)
def test_order_internal_auth_marks_context_only_after_valid_token(
        monkeypatch, module_name):
    module = importlib.import_module(module_name)
    from MAPstore.core.config import settings

    monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", "order-internal-test-token")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "order-internal-test-token")
    request = Request({
        "type": "http", "method": "POST", "path": "/internal/order",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })

    with pytest.raises(HTTPException):
        module.verify_internal(request, "invalid")
    assert not getattr(request.state, "commerce_service_context", False)

    module.verify_internal(request, "order-internal-test-token")
    assert request.state.commerce_service_context is True


@pytest.mark.parametrize(
    "module_name",
    ["MAPstore.services.shop_catalog.internal_api",
     "MAPstore.services.shop_catalog.platform_admin_api",
     "MAPstore.services.shop_catalog.content_products_api"],
)
def test_catalog_internal_auth_marks_context_only_after_valid_token(
        monkeypatch, module_name):
    module = importlib.import_module(module_name)
    from MAPstore.core.config import settings

    monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", "catalog-internal-test-token")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "catalog-internal-test-token")
    request = Request({
        "type": "http", "method": "POST", "path": "/internal/catalog",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })

    with pytest.raises(HTTPException):
        module.verify_internal(request, "invalid")
    assert not getattr(request.state, "commerce_service_context", False)

    module.verify_internal(request, "catalog-internal-test-token")
    assert request.state.commerce_service_context is True


@pytest.mark.parametrize(
    "module_name",
    ["MAPstore.services.shop_erp.customer_internal_api",
     "MAPstore.services.shop_erp.storefront_internal_api",
     "MAPstore.services.shop_erp.events_internal_api",
     "MAPstore.services.shop_erp.notifications_internal_api",
     "MAPstore.services.shop_erp.inventory_internal_api",
     "MAPstore.services.shop_erp.marketing_api"],
)
def test_erp_internal_auth_marks_context_only_after_valid_token(
        monkeypatch, module_name):
    module = importlib.import_module(module_name)
    from MAPstore.core.config import settings

    monkeypatch.setattr(settings, "COMMERCE_INTERNAL_TOKEN", "erp-internal-test-token")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "erp-internal-test-token")
    request = Request({
        "type": "http", "method": "POST", "path": "/internal/erp",
        "headers": [], "query_string": b"", "server": ("test", 80),
        "client": ("test", 1), "scheme": "http",
    })

    with pytest.raises(HTTPException):
        module.verify_internal(request, "invalid")
    assert not getattr(request.state, "commerce_service_context", False)

    module.verify_internal(request, "erp-internal-test-token")
    assert request.state.commerce_service_context is True


@pytest.mark.asyncio
async def test_erp_ai_platform_usage_is_recorded_through_rpc(monkeypatch):
    from types import SimpleNamespace

    from MAPstore.core.config import settings
    from MAPstore.runtime.thor_agent_connector import thor_agent_connector as platform_client
    from MAPstore.services.shop_erp.erp_ai import _record_token_usage

    monkeypatch.setattr(settings, "THOR_PLATFORM_SERVICE_URL", "http://platform.test")
    calls = []

    async def record_usage(payload, db=None):
        calls.append((payload, db))
        return True

    monkeypatch.setattr(platform_client, "record_usage", record_usage)
    await _record_token_usage(
        "tenant-1", "model-1",
        SimpleNamespace(usage={"prompt": 2, "completion": 3}, cost_usd=0.01))

    assert len(calls) == 1
    payload, db = calls[0]
    assert db is None
    assert payload["tenant_id"] == "tenant-1"
    assert payload["quantity"] == 5
    assert payload["detail"]["source"] == "erp_ai"
