"""Static delivery gates for independent default Commerce/Thor deployments."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
BUSINESS = ("shop-catalog", "shop-order", "shop-support", "shop-erp")
COMPOSES = ("docker-compose.yml", "docker-compose.shop.yml")
FORBIDDEN_COMMERCE_AUTH = {"JWT_SECRET", "JWT_KEYS", "JWT_ACTIVE_KID", "INTERNAL_TOKEN", "PLATFORM_SERVICE_URL"}


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value if key.tag != "tag:yaml.org,2002:merge"]
        assert len(keys) == len(set(keys)), f"Duplicate YAML keys: {keys}"
        return super().construct_mapping(node, deep=deep)


def compose(filename):
    return yaml.load((ROOT / filename).read_text(), Loader=UniqueLoader)


def k8s(filename="MAPstore/deploy/k8s-shop.yaml"):
    docs = list(yaml.load_all((ROOT / filename).read_text(), Loader=UniqueLoader))
    return [item for doc in docs if doc for item in (doc.get("items", []) if doc.get("kind") == "List" else [doc])]


@pytest.mark.parametrize("filename", COMPOSES)
def test_commerce_identity_database_and_redis_are_default_services(filename):
    services = compose(filename)["services"]
    for name in ("shop-identity", "shop-identity-db", "shop-identity-redis", "commerce-identity-schema-release"):
        assert name in services, f"{name} must be part of default Commerce startup"
        assert not services[name].get("profiles")
    identity = services["shop-identity"]
    assert identity["depends_on"]["commerce-identity-schema-release"]["condition"] == "service_completed_successfully"
    assert "shop-identity-redis" in identity["depends_on"]
    env = identity["environment"]
    assert env["SERVICE_ROLE"] == "commerce-identity"
    assert "commerce_identity_runtime" in env["COMMERCE_IDENTITY_DATABASE_URL"]
    assert "shop-identity" in env["COMMERCE_IDENTITY_URL"]
    assert "shop-identity-redis" in env["COMMERCE_REDIS_URL"]
    assert not FORBIDDEN_COMMERCE_AUTH & env.keys()


@pytest.mark.parametrize("filename", COMPOSES)
@pytest.mark.parametrize("name", BUSINESS)
def test_commerce_runtime_uses_owned_identity_and_credential_fields(filename, name):
    services = compose(filename)["services"]
    env = services[name]["environment"]
    assert not FORBIDDEN_COMMERCE_AUTH & env.keys()
    assert "shop-identity" in env["COMMERCE_IDENTITY_URL"]
    assert env["COMMERCE_JWT_KEYS"].startswith("${COMMERCE_JWT_KEYS:?")
    assert env["COMMERCE_JWT_ACTIVE_KID"].startswith("${COMMERCE_JWT_ACTIVE_KID:?")
    assert env["COMMERCE_INTERNAL_TOKEN"].startswith("${COMMERCE_INTERNAL_TOKEN:?")
    assert env["THOR_PLATFORM_SERVICE_URL"] == "${THOR_PLATFORM_SERVICE_URL:-}"
    assert env["COMMERCE_THOR_CONNECTOR_TOKEN"] == "${COMMERCE_THOR_CONNECTOR_TOKEN:-}"
    assert env["DB_ALLOW_SHARED_FALLBACK"] == "false"
    assert not services[name].get("env_file")
    assert services[name]["depends_on"]["shop-identity"]["condition"] == "service_healthy"


def test_standalone_has_no_thor_database_image_or_role_mount():
    services = compose("docker-compose.shop.yml")["services"]
    assert "postgres" not in services
    for service in services.values():
        assert "agent_platform" not in str(service)
        assert "thor/deploy" not in str(service)
        assert "thor/Dockerfile" not in str(service)
    assert not {"agent", "worker", "scheduler", "sandbox-reaper"} & services.keys()


def test_full_stack_has_separate_thor_and_commerce_public_entrypoints():
    services = compose("docker-compose.yml")["services"]
    assert "thor.platform.main" in services["api"]["command"]
    assert "MAPstore.gateway.app" in services["shop-gateway"]["command"]
    assert services["api"]["ports"] == ["127.0.0.1:8000:8000"]
    assert services["shop-gateway"]["ports"] == ["127.0.0.1:8001:8000"]
    assert not any("MAPstore" in volume for volume in services["api"].get("volumes", []))


@pytest.mark.parametrize("filename", COMPOSES)
def test_order_inventory_outbox_has_owned_erp_transport_url(filename):
    env = compose(filename)["services"]["shop-order"]["environment"]
    assert env["COMMERCE_ERP_SERVICE_URL"] == "http://shop-erp:8000"


@pytest.mark.parametrize("filename", COMPOSES)
def test_order_payout_credentials_are_explicit_and_not_in_other_apps(filename):
    services = compose(filename)["services"]
    for key in ("PAYOUT_STRIPE_WEBHOOK_SECRET", "PAYOUT_WISE_WEBHOOK_SECRET"):
        assert services["shop-order"]["environment"][key] == "${" + key + ":-}"
        for name in ("shop-catalog", "shop-support", "shop-erp", "shop-identity"):
            assert key not in services[name]["environment"]
    assert services["shop-order"]["environment"]["PAYOUT_SANDBOX"] == "${PAYOUT_SANDBOX:-false}"


@pytest.mark.parametrize("filename", COMPOSES)
@pytest.mark.parametrize("job,owners", [("catalog-support-schema-release", ["catalog", "support"]), ("commerce-schema-release", ["order", "erp"])])
def test_release_jobs_run_owner_migrations_and_verification_without_runtime_settings(filename, job, owners):
    services = compose(filename)["services"]
    service = services[job]
    assert service["command"] == ["python", "-m", "MAPstore.scripts.commerce_release", "apply-and-verify", "--owners", *owners]
    assert not service.get("profiles")
    assert not service.get("env_file")
    assert service.get("restart", "no") == "no"
    env = service["environment"]
    assert "ENV" not in env and "SERVICE_ROLE" not in env
    assert not {"JWT_SECRET", "COMMERCE_JWT_KEYS", "COMMERCE_INTERNAL_TOKEN"} & env.keys()
    configured = {key for key, value in env.items() if "DATABASE" in key and value}
    assert configured == {f"{owner.upper()}_DATABASE_ADMIN_URL" for owner in owners}
    for owner in owners:
        assert env[f"{owner.upper()}_DATABASE_ADMIN_URL"].startswith("${" + owner.upper() + "_DATABASE_ADMIN_URL:?")
        assert services["shop-" + owner]["depends_on"][job]["condition"] == "service_completed_successfully"


@pytest.mark.parametrize("filename", ("docker-compose.yml", "docker-compose.thor.yml"))
def test_thor_optional_connectors_are_explicit_and_do_not_receive_commerce_internal_credentials(filename):
    services = compose(filename)["services"]
    for name in ("api", "agent", "worker", "scheduler"):
        env = services[name]["environment"]
        assert env["THOR_COMMERCE_SERVICE_TOKEN"] == "${THOR_COMMERCE_SERVICE_TOKEN:-}"
        assert env["THOR_COMMERCE_SERVICE_IDENTITY"] == "${THOR_COMMERCE_SERVICE_IDENTITY:-}"
        assert env["COMMERCE_THOR_CONNECTOR_TOKEN"] == "${COMMERCE_THOR_CONNECTOR_TOKEN:-}"
        assert env["COMMERCE_THOR_ANALYTICS_TOKEN"] == "${COMMERCE_THOR_ANALYTICS_TOKEN:-}"
        assert env["COMMERCE_THOR_MODEL_TOKEN"] == "${COMMERCE_THOR_MODEL_TOKEN:-}"
        assert "COMMERCE_INTERNAL_TOKEN" not in env
        assert "COMMERCE_JWT_KEYS" not in env
        assert env["THOR_SIGNAL_CONNECTORS_ENABLED"] == "${THOR_SIGNAL_CONNECTORS_ENABLED:-false}"
    if filename.endswith("thor.yml"):
        for name in ("api", "scheduler"):
            for key, value in services[name]["environment"].items():
                if key in {"CATALOG_SERVICE_URL", "ORDER_SERVICE_URL", "ERP_SERVICE_URL", "SUPPORT_SERVICE_URL"}:
                    assert not value or value.endswith(":-}")


@pytest.mark.parametrize("filename", COMPOSES)
def test_optional_signals_are_not_enabled_by_fresh_grants_and_no_warehouse_credentials_cross_apps(filename):
    services = compose(filename)["services"]
    for name in BUSINESS:
        assert not any(key.startswith("DORIS_") for key in services[name]["environment"])
    erp_env = services["shop-erp"]["environment"]
    for key in ("COMMERCE_SIGNAL_CONNECTORS", "COMMERCE_OUTCOME_CONNECTORS", "COMMERCE_SIGNAL_PROVENANCE"):
        assert erp_env[key] == "${" + key + ":-}"
    for key in ("COMMERCE_SIGNAL_TOKEN", "COMMERCE_OUTCOME_TOKEN"):
        assert erp_env[key] == "${" + key + ":-}"
        for name in ("shop-identity", "shop-catalog", "shop-support", "shop-order"):
            assert key not in services[name]["environment"]
    assert services["shop-order"]["environment"]["COMMERCE_SIGNAL_PROVENANCE"] == "${COMMERCE_SIGNAL_PROVENANCE:-}"


def test_commerce_kubernetes_identity_and_credentials_are_independent():
    docs = k8s()
    for doc in docs:
        if doc["kind"] != "Deployment":
            continue
        name = doc["metadata"]["name"]
        container = doc["spec"]["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry for entry in container.get("env", [])}
        assert not FORBIDDEN_COMMERCE_AUTH & env.keys()
        assert len(env) == len(container.get("env", []))
        assert "COMMERCE_INTERNAL_TOKEN" in env
        if name in BUSINESS:
            assert env["COMMERCE_IDENTITY_URL"]["value"] == "http://shop-identity:8000"
            for key in ("COMMERCE_JWT_KEYS", "COMMERCE_JWT_ACTIVE_KID", "COMMERCE_INTERNAL_TOKEN"):
                secret = env[key]["valueFrom"]["secretKeyRef"]
                assert secret["key"] == key and not secret.get("optional")
            for key in ("THOR_PLATFORM_SERVICE_URL", "COMMERCE_THOR_CONNECTOR_TOKEN", "COMMERCE_THOR_SERVICE_CREDENTIALS"):
                assert env[key]["valueFrom"]["secretKeyRef"]["optional"] is True


def test_commerce_kubernetes_release_jobs_do_not_load_runtime_auth_settings():
    docs = k8s()
    for name, owners in (("commerce-catalog-support-schema-release", ["catalog", "support"]), ("commerce-schema-release", ["order", "erp"])):
        job = next(doc for doc in docs if doc["metadata"]["name"] == name)
        container = job["spec"]["template"]["spec"]["containers"][0]
        assert container["command"] == ["python", "-m", "MAPstore.scripts.commerce_release", "apply-and-verify", "--owners", *owners]
        env = {entry["name"]: entry for entry in container["env"]}
        assert not {"ENV", "SERVICE_ROLE", "JWT_SECRET", "COMMERCE_INTERNAL_TOKEN"} & env.keys()
        assert not container.get("envFrom")


def test_kubernetes_owns_identity_database_and_redis_and_mounts_persistent_data():
    docs = k8s("MAPstore/deploy/k8s-shop-databases.yaml")
    states = {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == "StatefulSet"}
    assert {"shop-identity-db", "shop-identity-redis"} <= states.keys()
    for state in states.values():
        container = state["spec"]["template"]["spec"]["containers"][0]
        assert any(mount["name"] == "data" for mount in container["volumeMounts"])
    sql = next(doc for doc in docs if doc["kind"] == "ConfigMap")["data"]["init.sql"]
    assert "commerce_identity_runtime" in sql
    assert sql == (ROOT / "MAPstore/deploy/shop-db-runtime-roles.sql").read_text()


def test_env_examples_do_not_require_thor_identity_for_commerce():
    source = (ROOT / "MAPstore/.env.example").read_text()
    assignments = dict(line.split("=", 1) for line in source.splitlines() if line and not line.startswith("#") and "=" in line)
    assert assignments["COMMERCE_AUTH_MODE"] == "commerce"
    assert assignments["COMMERCE_INTERNAL_TOKEN"] == ""
    assert assignments["COMMERCE_IDENTITY_URL"] == "http://shop-identity:8000"
    assert not FORBIDDEN_COMMERCE_AUTH & assignments.keys()
    assert "DATABASE_URL" not in assignments
    assert assignments["COMMERCE_THOR_ANALYTICS_TOKEN"] == ""
    assert assignments["COMMERCE_THOR_MODEL_TOKEN"] == ""


@pytest.mark.parametrize("filename", ("docker-compose.yml", "docker-compose.thor.yml", "docker-compose.shop.yml"))
def test_compose_interpolates_without_optional_cross_app_credentials_or_service_url(filename):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI is needed for read-only Compose interpolation")
    source = (ROOT / filename).read_text()
    required = set(re.findall(r"\$\{([A-Z0-9_]+):\?", source))
    env = {"PATH": os.environ["PATH"], **{key: "configuration-only-credential-00000000001" for key in required}}
    env.update({"COMMERCE_JWT_KEYS": '{"commerce-1":"configuration-only-commerce-key-0000001"}',
                "COMMERCE_JWT_ACTIVE_KID": "commerce-1"})
    for owner in ("catalog", "order", "support", "erp"):
        env[owner.upper() + "_DATABASE_ADMIN_URL"] = f"postgresql+asyncpg://{owner}_admin:configuration-only@shop-{owner}-db:5432/shop_{owner}"
    result = subprocess.run([docker, "compose", "--env-file", "/dev/null", "-f", filename, "config", "--no-env-resolution", "--format", "json"],
                            cwd=ROOT, env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    services = rendered["services"]
    if filename == "docker-compose.shop.yml":
        assert "postgres" not in services
        assert "shop-identity" in services
    if filename == "docker-compose.thor.yml":
        assert "shop-identity" not in services
        assert not set(BUSINESS) & services.keys()
    if filename != "docker-compose.shop.yml":
        assert services["agent"]["environment"]["THOR_SIGNAL_CONNECTORS_ENABLED"] == "false"
