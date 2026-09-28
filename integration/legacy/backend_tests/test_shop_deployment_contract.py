"""Static regression coverage for independent Commerce entrypoints and dependencies.

These checks need neither a Docker daemon nor a Kubernetes cluster. They do
not claim that identity, analytics, migrations, or deployed probes are healthy.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import json

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
BUSINESS_SERVICES = ("shop-catalog", "shop-order", "shop-support", "shop-erp")
# Interpolation-only sentinels. No service is started and no network connection
# is attempted with these values; they are not operational configuration.
CONFIG_ONLY = {
    "COMMERCE_PLATFORM_TENANT_ID": "config-only-commerce-tenant",
    "COMMERCE_JWT_KEYS": '{"commerce-1":"configuration-only-commerce-key-0000001"}',
    "COMMERCE_JWT_ACTIVE_KID": "commerce-1",
    "COMMERCE_INTERNAL_TOKEN": "configuration-only-commerce-token-0000001",
    "COMMERCE_IDENTITY_DB_ADMIN_PASSWORD": "configuration-only-identity-owner",
    "COMMERCE_IDENTITY_DATABASE_ADMIN_URL": "postgresql+asyncpg://commerce_identity_admin:config-only@shop-identity-db:5432/commerce_identity",
    "COMMERCE_S3_ACCESS_KEY": "config-only-commerce-s3",
    "COMMERCE_S3_SECRET_KEY": "config-only-commerce-s3-secret",
    "COMMERCE_S3_BUCKET": "commerce-owned-config-only",
    "COMMERCE_AFTER_SALES_HMAC_KEY": "config-only-commerce-after-sales-key-32bytes",
    "COMMERCE_AFTER_SALES_REPLAY_REDIS_URL": "redis://replay.invalid:6379/1",
    **{f"{owner.upper()}_DATABASE_ADMIN_URL":
       f"postgresql+asyncpg://{owner}_admin:config-only@shop-{owner}-db:5432/shop_{owner}"
       for owner in ("catalog", "support", "order", "erp")},
}


def _compose():
    return yaml.safe_load((ROOT / "docker-compose.shop.yml").read_text())


def _k8s():
    return [doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text()) if doc]


def test_standalone_compose_has_identity_and_business_entrypoint():
    services = _compose()["services"]
    for name in BUSINESS_SERVICES:
        assert services[name]["environment"]["THOR_PLATFORM_SERVICE_URL"] == "${THOR_PLATFORM_SERVICE_URL:-}"
        assert services[name]["depends_on"]["shop-identity"] == {"condition": "service_healthy"}
    api = services["api"]
    assert "MAPstore.gateway.app:app" in api["command"]
    assert "127.0.0.1:8000:8000" in api["ports"]
    assert api["build"]["dockerfile"] == "MAPstore/gateway/Dockerfile"
    assert api["environment"]["COMMERCE_IDENTITY_URL"] == "${COMMERCE_IDENTITY_URL:-http://shop-identity:8000}"
    for name in BUSINESS_SERVICES:
        key = name.removeprefix("shop-").upper() + "_URL"
        assert api["environment"][f"COMMERCE_{key}"] == f"http://{name}:8000"
    assert "volumes" not in api


def test_standalone_gateway_does_not_gain_database_or_agent_authority():
    services = _compose()["services"]
    assert not {"agent", "worker", "scheduler", "sandbox-reaper"} & services.keys()
    env = services["api"]["environment"]
    assert not any("DATABASE" in key or "SECRET" in key for key in env)
    assert all("thor/Dockerfile" not in str(service.get("build", {}))
               for service in services.values())
    for name in BUSINESS_SERVICES:
        assert services[name]["environment"]["DB_ALLOW_SHARED_FALLBACK"] == "false"


def test_standalone_analytics_is_optional_http_only_not_warehouse_authority():
    env = _compose()["services"]["shop-erp"]["environment"]
    assert not any(key.startswith("DORIS_") for key in env)
    assert env["THOR_PLATFORM_SERVICE_URL"] == "${THOR_PLATFORM_SERVICE_URL:-}"
    assert env["ANALYTICS_DATA_API_ENABLED"] == "${ANALYTICS_DATA_API_ENABLED:-true}"
    assert env["ANALYTICS_PG_FALLBACK_ENABLED"] == "${ANALYTICS_PG_FALLBACK_ENABLED:-false}"


@pytest.mark.parametrize("service,release", [
    ("shop-catalog", "catalog-support-schema-release"),
    ("shop-support", "catalog-support-schema-release"),
    ("shop-order", "commerce-schema-release"),
    ("shop-erp", "commerce-schema-release"),
])
def test_compose_startup_waits_for_owner_schema_gate(service, release):
    services = _compose()["services"]
    assert services[service]["depends_on"].get(release) == {
        "condition": "service_completed_successfully"}
    assert "profiles" not in services[release]
    assert services[release].get("restart", "no") == "no"


def test_bootstrap_does_not_send_order_or_erp_through_global_migrations():
    services = _compose()["services"]
    bootstrap = services["catalog-support-schema-release"]
    assert bootstrap["build"]["dockerfile"] == "MAPstore/scripts/Dockerfile.catalog-support"
    assert "env_file" not in bootstrap
    env = bootstrap["environment"]
    for key in ("DATABASE_URL", "ORDER_DATABASE_URL", "ERP_DATABASE_URL",
                "CATALOG_DATABASE_URL", "SUPPORT_DATABASE_URL",
                "AGENT_CONTROL_DATABASE_URL"):
        assert env.get(key, "") == ""
    assert bootstrap["command"] == [
        "python", "-m", "MAPstore.scripts.commerce_release",
        "apply-and-verify", "--owners", "catalog", "support"]
    assert "ENV" not in env and "SERVICE_ROLE" not in env
    assert "support-schema-release" not in services


def test_compose_never_migrates_shared_platform_schema():
    services = _compose()["services"]
    assert "platform-db-migrate" not in services
    for name, service in services.items():
        command = service.get("command", "")
        command = command if isinstance(command, str) else " ".join(command)
        assert "init_db.py" not in command
        if name == "commerce-identity-schema-release":
            assert "MAPstore/identity/alembic.ini" in command
        else:
            assert "alembic" not in command.lower()
        assert service.get("environment", {}).get("DATABASE_ADMIN_URL", "") == ""
    assert "DATABASE_ADMIN_URL=" not in (ROOT / "MAPstore/.env.example").read_text().splitlines()


@pytest.mark.parametrize("legacy_pythonpath", [False, True])
def test_catalog_support_bootstrap_help_does_not_shadow_stdlib_platform(legacy_pythonpath):
    result = subprocess.run(
        [sys.executable, "integration/commerce/scripts/split_databases.py", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "ENV": "test", "NACOS_ENABLED": "false",
             "DATABASE_URL": "", "AGENT_CONTROL_DATABASE_URL": "",
             "ORDER_DATABASE_URL": "", "ERP_DATABASE_URL": "",
             "CATALOG_DATABASE_URL": "", "SUPPORT_DATABASE_URL": "",
             "PYTHONPATH": str(ROOT / "thor") if legacy_pythonpath else str(ROOT)},
    )
    assert result.returncode == 0, result.stderr
    assert "schema-verify" in result.stdout


def test_commerce_schema_runner_has_own_pythonpath():
    services = _compose()["services"]
    assert "PYTHONPATH" not in services["api"]["environment"]
    assert services["catalog-support-schema-release"]["environment"]["PYTHONPATH"] == "/srv/commerce"


def test_commerce_release_module_help_in_image_module_layout(tmp_path):
    # The image uses -m with /srv/backend as working directory. This checks
    # module imports with local dependencies, not a built image.
    result = subprocess.run(
        [sys.executable, "-m", "MAPstore.scripts.commerce_release", "--help"], cwd=ROOT,
        capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT),
             "ENV": "test", "NACOS_ENABLED": "false", "DATABASE_URL": "",
             "AGENT_CONTROL_DATABASE_URL": "", "CATALOG_DATABASE_URL": "",
             "ORDER_DATABASE_URL": "", "ERP_DATABASE_URL": "", "SUPPORT_DATABASE_URL": ""},
    )
    assert result.returncode == 0, result.stderr
    assert "apply-and-verify" in result.stdout


def test_k8s_gateway_is_commerce_owned_and_thor_url_is_optional():
    docs = _k8s()
    services = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Service"}
    gateway = next(d for d in docs if d["kind"] == "Deployment"
                   and d["metadata"]["name"] == "shop-gateway")
    assert services["api"]["spec"]["selector"] == {"app": "shop-gateway"}
    assert gateway["spec"]["template"]["metadata"]["labels"] == {"app": "shop-gateway"}
    container = gateway["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith("shop-gateway:latest")
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert next(v for v in container["env"] if v["name"] == "COMMERCE_IDENTITY_URL")["value"] == "http://shop-identity:8000"
    for deployment in (d for d in docs if d["kind"] == "Deployment"
                       and d["metadata"]["name"] in BUSINESS_SERVICES):
        env = {v["name"]: v for v in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
        assert "PLATFORM_SERVICE_URL" not in env
        assert env["THOR_PLATFORM_SERVICE_URL"]["valueFrom"]["secretKeyRef"] == {
            "name": f"{deployment['metadata']['name']}-env",
            "key": "THOR_PLATFORM_SERVICE_URL", "optional": True}
    assert not any(d["metadata"]["name"] == "shop-identity-proxy" for d in docs)


def _ingress():
    return next(d for d in _k8s() if d["kind"] == "Ingress")


@pytest.mark.parametrize("prefix,parent", [
    ("/v1/shop/saved-searches", "/v1/shop"),
    ("/v1/shop/catalog-admin", "/v1/shop"),
    ("/v1/erp/content-governance", "/v1/erp"),
])
def test_catalog_ingress_prefixes_precede_order_and_erp(prefix, parent):
    paths = _ingress()["spec"]["rules"][0]["http"]["paths"]
    by_path = {entry["path"]: entry for entry in paths}
    assert prefix in by_path, f"{prefix} would fall through to {parent}"
    entry = by_path[prefix]
    assert entry["pathType"] == "Prefix"
    assert entry["backend"]["service"] == {"name": "shop-catalog", "port": {"number": 8000}}
    assert paths.index(entry) < paths.index(by_path[parent])


def test_ingress_backends_exist_and_internal_routes_stay_private():
    ingress = _ingress()
    services = {d["metadata"]["name"]: d for d in _k8s() if d["kind"] == "Service"}
    for entry in ingress["spec"]["rules"][0]["http"]["paths"]:
        backend = entry["backend"]["service"]
        assert backend["name"] in services
        target = services[backend["name"]]
        assert target["metadata"]["namespace"] == ingress["metadata"]["namespace"]
        assert backend["port"]["number"] in [p["port"] for p in target["spec"]["ports"]]
    snippet = ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/server-snippet"]
    assert "location ~ ^/internal(?:/|$) { return 404; }" in snippet


def _compose_config(overrides, *options):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI required for Compose interpolation checks (no daemon needed)")
    return subprocess.run(
        [docker, "compose", "--env-file", "MAPstore/.env.example", "-f",
         "docker-compose.shop.yml", "config", "--no-env-resolution", *options],
        cwd=ROOT, text=True, capture_output=True,
        env={"PATH": os.environ["PATH"], **overrides}, timeout=30,
    )


@pytest.mark.parametrize("missing", CONFIG_ONLY)
def test_sample_env_blocks_each_unconfigured_prerequisite(missing):
    sample = (ROOT / "MAPstore/.env.example").read_text().splitlines()
    assert any(line.startswith(f"{missing}=") for line in sample)
    result = _compose_config({**CONFIG_ONLY, missing: ""}, "--quiet")
    assert result.returncode != 0
    assert f"required variable {missing} is missing a value" in result.stderr


def test_configured_sample_resolves_independent_identity_without_thor_contracts():
    result = _compose_config(CONFIG_ONLY, "--format", "json")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for service in services.values():
        assert set(service.get("depends_on", {})) <= services.keys()
    assert all(services[name]["environment"]["THOR_PLATFORM_SERVICE_URL"] == ""
               for name in BUSINESS_SERVICES)
    assert all("COMMERCE_REDIS_URL" in services[name]["environment"]
               for name in BUSINESS_SERVICES)
    assert services["api"]["environment"]["COMMERCE_IDENTITY_URL"] == "http://shop-identity:8000"
    assert "postgres" not in services


def test_platform_entrypoint_import_and_readiness_binding_need_no_agent_url():
    # Real entrypoint import and DB binding, with no startup/network activity.
    # The route's dependency is stubbed only to observe the domain it requests;
    # this is unit evidence, not a deployed /readyz health check.
    result = subprocess.run([sys.executable, "-c", """
import asyncio
import platform as stdlib_platform
assert stdlib_platform.python_implementation()
import thor.platform.main as platform
from thor.core import db
from thor.core.db_bindings import PLATFORM, AGENT_CONTROL
assert db.url_of(PLATFORM) == 'sqlite+aiosqlite:///:memory:'
try:
    db.url_of(AGENT_CONTROL)
except RuntimeError:
    pass
else:
    raise AssertionError('Agent DB must remain unconfigured')
async def record_domain(domain):
    assert domain == PLATFORM
    return {'ok': True}
platform.check_readiness = record_domain
assert asyncio.run(platform.readyz()) == {'ok': True}
"""], cwd=ROOT, text=True, capture_output=True, timeout=30,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT),
             "ENV": "test", "SERVICE_ROLE": "platform",
             "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
             "AGENT_CONTROL_DATABASE_URL": "", "DB_ALLOW_SHARED_FALLBACK": "false",
             "NACOS_ENABLED": "false", "JWT_KEYS": "{}"})
    assert result.returncode == 0, result.stderr
