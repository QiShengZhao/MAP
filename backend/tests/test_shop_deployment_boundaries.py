"""Static deployment guards for shop database and service boundaries."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
K8S_SHOP = ROOT / "backend/deploy/k8s-shop.yaml"
K8S_DATABASES = ROOT / "backend/deploy/k8s-shop-databases.yaml"
COMPOSE = ROOT / "docker-compose.yml"
ROLE_INIT = ROOT / "backend/deploy/shop-db-runtime-roles.sql"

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
        assert "env_file" not in services[service]
        for foreign_key in SHOP_DATABASES.values():
            if foreign_key != domain_key:
                assert foreign_key not in environment
        assert not any("ADMIN" in key for key in environment)


def test_shop_deployments_use_distinct_images() -> None:
    deployments = _shop_deployments()
    images = {
        service: deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        for service, deployment in deployments.items()
    }
    assert len(set(images.values())) == len(SHOP_DATABASES)
    for service, image in images.items():
        assert image.endswith(f"map-{service}:latest")

    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    for service in SHOP_DATABASES:
        assert compose[service]["image"] == f"map-{service}:local"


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
