"""Static deployment guards for shop database, payment, and service boundaries."""

import re
import subprocess
from pathlib import Path

from sqlalchemy import select
import yaml


ROOT = Path(__file__).resolve().parents[3]
K8S_SHOP = ROOT / "MAPstore/deploy/k8s-shop.yaml"
K8S_DATABASES = ROOT / "MAPstore/deploy/k8s-shop-databases.yaml"
COMPOSE = ROOT / "docker-compose.yml"
MICROSERVICE_DOCKERFILE = ROOT / "MAPstore/services/Dockerfile.microservice"
ORDER_API = ROOT / "MAPstore/services/shop_order/api.py"
ROLE_INIT = ROOT / "thor/deploy/shop-db-runtime-roles.sql"
ENV_EXAMPLE = ROOT / ".env.example"
PRODUCTION_ENV_EXAMPLE = ROOT / ".env.production.example"
FRONTEND_ROOTS = (ROOT / "MAPstore/webfront", ROOT / "MAPstore/static")

SHOP_STRIPE_KEYS = ("STRIPE_SHOP_KEY", "STRIPE_SHOP_WEBHOOK_SECRET")
SHOP_SMTP_KEYS = ("COMMERCE_SMTP_HOST", "COMMERCE_SMTP_PORT",
                  "COMMERCE_SMTP_USER", "COMMERCE_SMTP_PASSWORD",
                  "COMMERCE_SMTP_FROM")
SHOP_ADMIN_MAIL_KEY = "COMMERCE_PLATFORM_ADMIN_EMAILS"
SHOP_MAIL_KEYS = (*SHOP_SMTP_KEYS, SHOP_ADMIN_MAIL_KEY)
SHOP_NOTIFICATION_SECRET_KEYS = (
    "COMMERCE_LINE_CHANNEL_ACCESS_TOKEN",
    "COMMERCE_WHATSAPP_ACCESS_TOKEN",
    "COMMERCE_WHATSAPP_PHONE_NUMBER_ID",
    "COMMERCE_WHATSAPP_API_VERSION",
)
SHOP_RETURN_URL_KEYS = ("SHOP_PUBLIC_URL", "BILLING_PUBLIC_URL")
SHOP_PRODUCTION_ENV = ("ENV", "SERVICE_ROLE", "CORS_ORIGINS",
                       "TRUSTED_HOSTS", "SECURE_COOKIES")
SHOP_WEBHOOK_EVENTS = (
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "charge.refunded",
    "charge.dispute.created",
)

SHOP_DATABASES = {
    "shop-catalog": "CATALOG_DATABASE_URL",
    "shop-order": "ORDER_DATABASE_URL",
    "shop-support": "SUPPORT_DATABASE_URL",
    "shop-erp": "ERP_DATABASE_URL",
}


def _shop_deployments() -> dict[str, dict]:
    documents = yaml.safe_load_all(K8S_SHOP.read_text(encoding="utf-8"))
    return {
        document["metadata"]["name"]: document
        for document in documents
        if document
        and document.get("kind") == "Deployment"
        and document["metadata"]["name"] in SHOP_DATABASES
    }


def test_shop_k8s_pods_use_service_specific_secrets() -> None:
    """A shop Pod must never receive platform/other-domain DB credentials."""
    deployments = _shop_deployments()
    assert set(deployments) == set(SHOP_DATABASES)
    for service, database_key in SHOP_DATABASES.items():
        container = deployments[service]["spec"]["template"]["spec"]["containers"][0]
        expected_secret = f"{service}-env"
        assert "envFrom" not in container

        env = {item["name"]: item for item in container["env"]}
        assert env["ENV"] == {"name": "ENV", "value": "production"}
        assert env["SERVICE_ROLE"] == {
            "name": "SERVICE_ROLE", "value": service}
        assert env["SECURE_COOKIES"] == {
            "name": "SECURE_COOKIES", "value": "true"}
        for shared_key in ("CORS_ORIGINS", "TRUSTED_HOSTS"):
            assert env[shared_key]["valueFrom"]["secretKeyRef"] == {
                "name": expected_secret, "key": shared_key}
        for variable in (database_key, "DATABASE_URL"):
            reference = env[variable]["valueFrom"]["secretKeyRef"]
            assert reference == {"name": expected_secret, "key": database_key}
        assert env["DB_ALLOW_SHARED_FALLBACK"] == {"name": "DB_ALLOW_SHARED_FALLBACK", "value": "false"}
        for shared_key in ("JWT_SECRET", "REDIS_URL", "INTERNAL_TOKEN"):
            assert env[shared_key]["valueFrom"]["secretKeyRef"] == {
                "name": expected_secret, "key": shared_key}
        for foreign_key in SHOP_DATABASES.values():
            if foreign_key != database_key:
                assert foreign_key not in env
    order_env = {item["name"]: item for item in deployments["shop-order"][
        "spec"]["template"]["spec"]["containers"][0]["env"]}
    for key in (*SHOP_STRIPE_KEYS, "COMMERCE_SECRET_ENCRYPTION_KEYS",
                *SHOP_RETURN_URL_KEYS):
        assert order_env[key]["valueFrom"]["secretKeyRef"] == {
            "name": "shop-order-env", "key": key}
    erp_env = {item["name"]: item for item in deployments["shop-erp"][
        "spec"]["template"]["spec"]["containers"][0]["env"]}
    assert erp_env["ERP_SUPPLIER_WEBHOOK_SECRET"]["valueFrom"][
        "secretKeyRef"] == {
            "name": "shop-erp-env", "key": "ERP_SUPPLIER_WEBHOOK_SECRET"}


def test_shop_compose_overrides_shared_database_url() -> None:
    """The base compose file must be isolated without a local override file."""
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services = compose["services"]
    expected_urls = {
        "shop-catalog": "postgresql+asyncpg://catalog_runtime:catalog_runtime@shop-catalog-db:5432/shop_catalog",
        "shop-order": "postgresql+asyncpg://order_runtime:order_runtime@shop-order-db:5432/shop_order",
        "shop-support": "postgresql+asyncpg://support_runtime:support_runtime@shop-support-db:5432/shop_support",
        "shop-erp": "postgresql+asyncpg://erp_runtime:erp_runtime@shop-erp-db:5432/shop_erp",
    }
    for service, url in expected_urls.items():
        environment = services[service]["environment"]
        domain_key = SHOP_DATABASES[service]
        assert environment["DATABASE_URL"] == url
        assert environment[domain_key] == url
        assert environment["DB_ALLOW_SHARED_FALLBACK"] == "false"
        assert environment["ENV"] == "${ENV:-dev}"
        assert environment["SERVICE_ROLE"] == service
        assert environment["CORS_ORIGINS"].startswith("${CORS_ORIGINS:-")
        assert environment["TRUSTED_HOSTS"].startswith("${TRUSTED_HOSTS:-")
        assert environment["SECURE_COOKIES"] == "${SECURE_COOKIES:-false}"
        assert "env_file" not in services[service]
        for foreign_key in SHOP_DATABASES.values():
            if foreign_key != domain_key:
                assert foreign_key not in environment
        admin_keys = {SHOP_ADMIN_MAIL_KEY} if service == "shop-order" else set()
        assert not any("ADMIN" in key and key not in admin_keys
                       for key in environment)


def test_shop_compose_scopes_production_secrets_to_owning_services() -> None:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    assert services["shop-order"]["environment"]["COMMERCE_SECRET_ENCRYPTION_KEYS"] == (
        "${COMMERCE_SECRET_ENCRYPTION_KEYS:-}")
    assert services["shop-erp"]["environment"][
        "ERP_SUPPLIER_WEBHOOK_SECRET"] == "${ERP_SUPPLIER_WEBHOOK_SECRET:-}"
    for service in ("shop-catalog", "shop-support", "shop-erp"):
        assert "COMMERCE_SECRET_ENCRYPTION_KEYS" not in services[service]["environment"]
    for service in ("shop-catalog", "shop-order", "shop-support"):
        assert "ERP_SUPPLIER_WEBHOOK_SECRET" not in services[service]["environment"]


def test_shop_compose_wires_catalog_to_order_pricing_authority() -> None:
    """Catalog product detail needs Order-owned zone and tax-rule RPCs."""
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    assert services["shop-catalog"]["environment"]["ORDER_SERVICE_URL"] == (
        "http://shop-order:8000")


def test_shop_order_compose_injects_shop_stripe_secrets_explicitly() -> None:
    """Only shop-order receives the checkout key and webhook signing secret.

    The values deliberately remain Compose interpolations: production injects
    them from an external, mode-appropriate env file or secret manager, while
    local Compose can still start with empty values for non-payment work.
    """
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    order_env = services["shop-order"]["environment"]
    for key in SHOP_STRIPE_KEYS:
        assert order_env[key] == f"${{{key}:-}}"

    for service, config in services.items():
        if service == "shop-order":
            continue
        assert not SHOP_STRIPE_KEYS[0] in config.get("environment", {})
        assert not SHOP_STRIPE_KEYS[1] in config.get("environment", {})


def test_shop_order_k8s_injects_transactional_mail_from_service_secret() -> None:
    deployment = _shop_deployments()["shop-order"]
    env = {item["name"]: item for item in
           deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    for key in SHOP_MAIL_KEYS:
        assert env[key]["valueFrom"]["secretKeyRef"] == {
            "name": "shop-order-env", "key": key}


def test_shop_order_compose_injects_transactional_mail_only_to_order() -> None:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    order_env = services["shop-order"]["environment"]
    for key in SHOP_SMTP_KEYS:
        expected = ("${COMMERCE_SMTP_PORT:-465}"
                    if key == "COMMERCE_SMTP_PORT" else f"${{{key}:-}}")
        assert order_env[key] == expected
    assert order_env[SHOP_ADMIN_MAIL_KEY] == "${COMMERCE_PLATFORM_ADMIN_EMAILS:-}"
    erp_env = services["shop-erp"]["environment"]
    for key in SHOP_SMTP_KEYS:
        assert erp_env[key] == order_env[key]
    assert SHOP_ADMIN_MAIL_KEY not in erp_env
    for service, config in services.items():
        if service in {"shop-order", "shop-erp"}:
            continue
        assert not any(key in config.get("environment", {})
                       for key in SHOP_MAIL_KEYS)


def test_shop_erp_k8s_injects_commerce_smtp_from_its_service_secret() -> None:
    deployment = _shop_deployments()["shop-erp"]
    env = {item["name"]: item for item in
           deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    for key in SHOP_SMTP_KEYS:
        assert env[key]["valueFrom"]["secretKeyRef"] == {
            "name": "shop-erp-env", "key": key}
    for key in SHOP_NOTIFICATION_SECRET_KEYS:
        assert env[key]["valueFrom"]["secretKeyRef"] == {
            "name": "shop-erp-env", "key": key, "optional": True}

    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    erp_env = compose["shop-erp"]["environment"]
    assert erp_env["COMMERCE_LINE_CHANNEL_ACCESS_TOKEN"] == "${COMMERCE_LINE_CHANNEL_ACCESS_TOKEN:-}"
    assert erp_env["COMMERCE_WHATSAPP_ACCESS_TOKEN"] == "${COMMERCE_WHATSAPP_ACCESS_TOKEN:-}"


def test_shop_order_compose_passes_checkout_return_urls_explicitly() -> None:
    """The release-gate target is distinct from Order's checkout URLs."""
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    order_env = services["shop-order"]["environment"]
    for key in SHOP_RETURN_URL_KEYS:
        assert order_env[key] == f"${{{key}:-}}"
    assert "SHOP_BASE_URL" not in order_env


def test_shop_stripe_webhook_event_set_is_supported_and_documented() -> None:
    """Dashboard subscriptions must include every event the handler consumes."""
    provider = (ROOT / "MAPstore/backend/platform_services/payment/stripe.py").read_text(
        encoding="utf-8")
    readme = (ROOT / "MAPstore/README.md").read_text(encoding="utf-8")
    for event in SHOP_WEBHOOK_EVENTS:
        assert event in provider
        assert event in readme


def test_public_and_service_readiness_routes_are_declared() -> None:
    """A proxy can only forward readiness if every deployed app declares it."""
    for path in (
        ROOT / "thor/platform/main.py",
        ROOT / "MAPstore/services/shop_catalog/main.py",
        ROOT / "MAPstore/services/shop_order/main.py",
        ROOT / "MAPstore/services/shop_support/main.py",
        ROOT / "MAPstore/services/shop_erp/main.py",
    ):
        assert '@app.get("/readyz")' in path.read_text(encoding="utf-8")


def test_settlement_boundary_uses_platform_snapshot_not_order_orm() -> None:
    """Order settlement must not import/select platform SellerShop directly."""
    source = (ROOT / "MAPstore/backend/platform_services/shop_settlement.py").read_text(
        encoding="utf-8")
    assert "from thor.platform.infra.service_client import ns, platform_client" in source
    assert "select(SellerShop)" not in source
    assert "seller_shop_by_tenant(tenant_id, db=db)" in source


def test_cross_region_platform_and_stripe_webhook_have_explicit_budgets() -> None:
    """Cold Neon reads must not exceed the generic commerce RPC timeout."""
    source = (ROOT / "thor/platform/infra/service_client.py").read_text(
        encoding="utf-8")
    assert "_PLATFORM_TIMEOUT = httpx.Timeout(10.0, connect=2.0)" in source
    assert "request_timeout = _PLATFORM_TIMEOUT" in source
    assert "_CATALOG_TIMEOUT = httpx.Timeout(15.0, connect=2.0)" in source
    assert "request_timeout = _CATALOG_TIMEOUT" in source
    assert "_STRIPE_WEBHOOK_TIMEOUT = httpx.Timeout(15.0, connect=2.0)" in source
    assert "timeout=_STRIPE_WEBHOOK_TIMEOUT" in source


def test_analytics_runtime_and_explicit_fallback_are_deployable() -> None:
    """ERP must contain Registry imports and both dashboards expose rollback."""
    dockerfile = MICROSERVICE_DOCKERFILE.read_text(encoding="utf-8")
    assert "thor/data/analytics/metrics" in dockerfile
    assert "thor/governance/metric_repo.py" in dockerfile

    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    expected = "${ANALYTICS_PG_FALLBACK_ENABLED:-false}"
    data_api = "${ANALYTICS_DATA_API_ENABLED:-true}"
    assert services["api"]["environment"]["ANALYTICS_PG_FALLBACK_ENABLED"] == expected
    assert services["shop-erp"]["environment"]["ANALYTICS_PG_FALLBACK_ENABLED"] == expected
    assert services["api"]["environment"]["ANALYTICS_DATA_API_ENABLED"] == data_api
    assert services["shop-erp"]["environment"]["ANALYTICS_DATA_API_ENABLED"] == data_api


def test_erp_image_contains_durable_fulfillment_saga_model() -> None:
    """The isolated ERP image must not pass tests then fail imports at boot."""
    dockerfile = MICROSERVICE_DOCKERFILE.read_text(encoding="utf-8")
    erp_stage = dockerfile.split("FROM shop_runtime AS shop_erp", 1)[1]
    assert "fulfillment_saga_models.py" in erp_stage


def test_shop_images_copy_every_explicit_infra_client_dependency() -> None:
    """The shared image allow-list must cover all shop ``app.infra`` imports."""
    dockerfile = MICROSERVICE_DOCKERFILE.read_text(encoding="utf-8")
    for module in (
        "erp_customer_client.py",
        "erp_inventory_client.py",
        "waffo.py",
    ):
        assert f"thor/platform/infra/{module}" in dockerfile


async def test_settlement_accrual_uses_remote_shop_rate_snapshot(
        db_session, monkeypatch) -> None:
    """A split Order DB can accrue using a platform RPC DTO, not SellerShop ORM."""
    from MAPstore.backend.domain.commerce_order_models import Order, SellerLedgerEntry
    from MAPstore.backend.platform_services import shop_settlement

    calls: list[tuple[str, object]] = []

    async def fake_shop_by_tenant(tenant_id: str, db=None) -> dict:
        calls.append((tenant_id, db))
        return {
            "exists": True,
            "tenant_id": tenant_id,
            "store_slug": "remote-seller",
            "commission_rate_bps": 1250,
        }

    monkeypatch.setattr(shop_settlement.platform_client,
                        "seller_shop_by_tenant", fake_shop_by_tenant)
    order = Order(
        tenant_id="buyer-tenant", seller_tenant_id="seller-tenant",
        user_id="buyer", order_no="SHOP-RPC-SETTLE", status="paid",
        currency="USD", subtotal_cents=10000, total_cents=10000,
        address={})
    db_session.add(order)
    await db_session.flush()

    result = await shop_settlement.accrue_order_paid(db_session, order)
    assert result == {"base_cents": 10000, "commission_cents": 1250,
                      "net_cents": 8750}
    assert calls == [("seller-tenant", db_session)]
    rows = (await db_session.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.ref_id == order.id))).all()
    assert {(row.entry_type, row.amount_cents) for row in rows} == {
        (shop_settlement.SALE, 10000),
        (shop_settlement.COMMISSION, -1250),
    }


async def test_internal_platform_shop_routes_bind_rls_context(monkeypatch) -> None:
    """Trusted shop RPCs must bind tenant/service RLS before local queries."""
    from thor.platform.api import routes_internal
    from thor.platform.infra import service_client

    events: list[tuple[str, str]] = []

    class FakeDb:
        async def commit(self):
            events.append(("commit", ""))

    class FakePlatformClient:
        def __init__(self, force_local=False):
            assert force_local is True

        async def platform_tenant_id(self, db):
            events.append(("platform_tenant_id", ""))
            return "platform-tenant"

        async def ensure_platform_shop(self, db):
            events.append(("ensure", ""))
            return {"id": "platform-shop"}

        async def apply_seller_shop(self, *, tenant_id, **kwargs):
            events.append(("apply", tenant_id))
            return {"ok": True}

        async def list_active_seller_shops(self, db):
            events.append(("list", ""))
            return []

        async def seller_shop_by_tenant(self, tenant_id, db):
            events.append(("by_tenant", tenant_id))
            return {"exists": False}

        async def seller_shop_by_slug(self, slug, db):
            events.append(("by_slug", slug))
            return {"exists": False}

    async def fake_set_tenant_context(db, tenant_id):
        events.append(("tenant_context", tenant_id))

    async def fake_set_service_context(db):
        events.append(("service_context", ""))

    monkeypatch.setattr(service_client, "PlatformClient", FakePlatformClient)
    monkeypatch.setattr(routes_internal, "set_tenant_context",
                        fake_set_tenant_context)
    monkeypatch.setattr(routes_internal, "set_service_context",
                        fake_set_service_context)
    db = FakeDb()

    req = routes_internal.SellerShopApplyReq(
        tenant_id="seller-tenant", store_name="Seller", store_slug="seller")
    await routes_internal.internal_apply_shop(req, db)
    await routes_internal.internal_list_shops(db)
    await routes_internal.internal_shop_by_tenant("lookup-tenant", db)
    await routes_internal.internal_ensure_platform_shop(db)
    await routes_internal.internal_shop_by_slug("seller", db)

    assert events == [
        ("tenant_context", "seller-tenant"),
        ("apply", "seller-tenant"),
        ("commit", ""),
        ("service_context", ""),
        ("list", ""),
        ("tenant_context", "lookup-tenant"),
        ("by_tenant", "lookup-tenant"),
        ("platform_tenant_id", ""),
        ("tenant_context", "platform-tenant"),
        ("ensure", ""),
        ("commit", ""),
        ("service_context", ""),
        ("by_slug", "seller"),
    ]


def test_shop_order_image_loads_mailer_before_serving_orders() -> None:
    """A missing notification dependency must fail readiness, not checkout."""
    dockerfile = MICROSERVICE_DOCKERFILE.read_text(encoding="utf-8")
    assert "thor/security/mailer.py" in dockerfile

    source = ORDER_API.read_text(encoding="utf-8")
    module_import = "from MAPstore.backend.platform_services import shop_mail"
    assert module_import in source
    assert source.index(module_import) < source.index('@router.post("/orders")')


def test_order_quote_uses_owner_local_tax_rule_resolver() -> None:
    """Order must not call its own remote-only OrderClient for tax quotes."""
    source = ORDER_API.read_text(encoding="utf-8")
    assert "from MAPstore.services.shop_common import _resolve_tax_rule" in source
    assert "resolve_tax_rule as _resolve_tax_rule" not in source


def test_shop_stripe_secrets_are_documented_in_both_env_templates() -> None:
    """Both templates must declare the same shop-only payment inputs."""
    for path in (ENV_EXAMPLE, PRODUCTION_ENV_EXAMPLE):
        text = path.read_text(encoding="utf-8")
        names = {
            line.split("=", 1)[0].strip()
            for line in text.splitlines()
            if line and not line.lstrip().startswith("#") and "=" in line
        }
        assert set(SHOP_STRIPE_KEYS) <= names

    production = PRODUCTION_ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in SHOP_STRIPE_KEYS:
        line = next(line for line in production.splitlines()
                    if line.startswith(f"{key}="))
        assert "<" in line and ">" in line


def test_shop_stripe_secrets_never_appear_in_frontend_sources_or_artifacts() -> None:
    """Private checkout credentials belong to the order service only."""
    secret_pattern = re.compile(
        r"STRIPE_SHOP_(?:KEY|WEBHOOK_SECRET)|"
        r"(?:sk|whsec)_(?:test|live)_[A-Za-z0-9]+"
    )
    for root in FRONTEND_ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if (not path.is_file() or "node_modules" in path.parts
                    or path.is_relative_to(
                        ROOT / "MAPstore/webfront/apps/shopfront/acceptance")):
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            assert not secret_pattern.search(content), path


def test_root_secret_env_files_are_not_git_tracked() -> None:
    """Only the checked-in, placeholder templates may be root env files."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", ".env*"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=False,
    ).stdout.decode().split("\0")
    tracked = {path for path in tracked if path}
    assert tracked <= {".env.example", ".env.production.example"}


def test_shop_deployments_use_distinct_images() -> None:
    deployments = _shop_deployments()
    images = {
        service: deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        for service, deployment in deployments.items()
    }
    assert len(set(images.values())) == len(SHOP_DATABASES)
    for service, image in images.items():
        assert image.endswith(f"/{service}:latest")

    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    for service in SHOP_DATABASES:
        assert compose[service]["image"] == f"{service}:local"


def test_shop_readiness_checks_dependencies_but_liveness_stays_process_only() -> None:
    deployments = _shop_deployments()
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    for service, deployment in deployments.items():
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
        if "livenessProbe" in container:
            assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
        command = " ".join(compose[service]["healthcheck"]["test"])
        assert "/readyz" in command


def test_platform_api_has_no_shop_database_credentials() -> None:
    api_env = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["api"]["environment"]
    for database_key in SHOP_DATABASES.values():
        assert api_env[database_key] == ""


def test_shop_database_bootstrap_separates_admin_and_runtime_roles() -> None:
    """DB owner/admin credentials must not be the app runtime credentials."""
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    expected = {
        "shop-catalog-db": "catalog_admin",
        "shop-order-db": "order_admin",
        "shop-support-db": "support_admin",
        "shop-erp-db": "erp_admin",
    }
    for service, admin in expected.items():
        assert compose["services"][service]["environment"]["POSTGRES_USER"] == admin
        assert "shop-db-runtime-roles.sql" in "\n".join(
            str(item) for item in compose["services"][service]["volumes"])

    documents = yaml.safe_load(K8S_DATABASES.read_text(encoding="utf-8"))
    stateful = {
        item["metadata"]["name"]: item for item in documents["items"]
        if item.get("kind") == "StatefulSet"
    }
    for service, admin in expected.items():
        container = stateful[service]["spec"]["template"]["spec"]["containers"][0]
        assert container["env"][0] == {"name": "POSTGRES_USER", "value": admin}
        assert container["volumeMounts"][0]["subPath"] == "init.sql"

    sql = ROLE_INIT.read_text(encoding="utf-8")
    assert "NOSUPERUSER" in sql
    assert "NOBYPASSRLS" in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES" in sql


def test_catalog_image_contains_marketplace_rls_dependency():
    source = MICROSERVICE_DOCKERFILE.read_text(encoding="utf-8")
    catalog = source.split("FROM shop_runtime AS shop_catalog\n", 1)[1].split("FROM shop_runtime AS shop_order", 1)[0]
    assert "public_catalog.py" not in catalog
    assert "MAPstore/services/shop_catalog" in catalog
    assert "thor/platform/infra/public_catalog.py" not in source
