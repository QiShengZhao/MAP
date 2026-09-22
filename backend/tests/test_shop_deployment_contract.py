"""Static regression coverage for Commerce entrypoints and shared dependencies.

These checks need neither a Docker daemon nor a Kubernetes cluster. They do
not claim that identity, analytics, migrations, or deployed probes are healthy.
"""
from pathlib import Path
from urllib.parse import urlsplit
import os
import shutil
import subprocess
import sys
import json

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
BUSINESS_SERVICES = ("shop-catalog", "shop-order", "shop-support", "shop-erp")
# Interpolation-only sentinels. No service is started and no network connection
# is attempted with these values; they are not operational configuration.
CONFIG_ONLY = {
    "DATABASE_URL": "postgresql+asyncpg://runtime:config-only@identity.invalid/identity",
    "DORIS_HOST": "warehouse.invalid", "DORIS_USER": "config-only",
    "DORIS_PASSWORD": "config-only", "S3_ACCESS_KEY": "config-only",
    "S3_SECRET_KEY": "config-only",
}


def _compose():
    return yaml.safe_load((ROOT / "docker-compose.shop.yml").read_text())


def _k8s():
    return [doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text()) if doc]


def test_standalone_compose_has_identity_and_business_entrypoint():
    services = _compose()["services"]
    for name in BUSINESS_SERVICES:
        identity = urlsplit(services[name]["environment"]["PLATFORM_SERVICE_URL"])
        assert identity.hostname in services, f"{name}: unresolved identity host"
    api = services["api"]
    assert "thor.platform.main:app" in api["command"]
    assert "127.0.0.1:8000:8000" in api["ports"]
    assert api["build"]["dockerfile"] == "thor/Dockerfile.platform"
    assert "/readyz" in " ".join(api["healthcheck"]["test"])
    for name in BUSINESS_SERVICES:
        key = name.removeprefix("shop-").upper() + "_SERVICE_URL"
        assert api["environment"][key] == f"http://{name}:8000"
    assert "./MAPstore/static/erp:/srv/MAPstore/static/erp:ro" in api["volumes"]


def test_standalone_identity_does_not_gain_commerce_or_agent_database_authority():
    services = _compose()["services"]
    assert not {"agent", "worker", "scheduler", "sandbox-reaper"} & services.keys()
    env = services["api"]["environment"]
    assert env["DATABASE_URL"].startswith("${DATABASE_URL:?")
    assert env["DB_ALLOW_SHARED_FALLBACK"] == "false"
    for key in ("AGENT_CONTROL_DATABASE_URL", "CATALOG_DATABASE_URL",
                "ORDER_DATABASE_URL", "SUPPORT_DATABASE_URL", "ERP_DATABASE_URL"):
        assert env[key] == ""
    for name in BUSINESS_SERVICES:
        assert services[name]["environment"]["DB_ALLOW_SHARED_FALLBACK"] == "false"


def test_standalone_analytics_requires_real_external_warehouse():
    env = _compose()["services"]["shop-erp"]["environment"]
    assert env["DORIS_HOST"].startswith("${DORIS_HOST:?")
    assert env["DORIS_USER"].startswith("${DORIS_USER:?")
    assert env["DORIS_PASSWORD"].startswith("${DORIS_PASSWORD:?")
    assert env["ANALYTICS_DATA_API_ENABLED"] == "${ANALYTICS_DATA_API_ENABLED:-true}"
    assert env["ANALYTICS_PG_FALLBACK_ENABLED"] == "${ANALYTICS_PG_FALLBACK_ENABLED:-false}"


@pytest.mark.parametrize("service,release", [
    ("shop-catalog", "catalog-support-bootstrap"),
    ("shop-support", "support-schema-release"),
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
    bootstrap = services["catalog-support-bootstrap"]
    assert "env_file" not in bootstrap
    env = bootstrap["environment"]
    for key in ("DATABASE_URL", "ORDER_DATABASE_URL", "ERP_DATABASE_URL",
                "AGENT_CONTROL_DATABASE_URL"):
        assert env.get(key, "") == ""
    assert "schema-verify" in " ".join(bootstrap["command"])
    support = services["support-schema-release"]
    assert support["depends_on"]["catalog-support-bootstrap"] == {
        "condition": "service_completed_successfully"}
    assert "env_file" not in support


def test_compose_never_migrates_shared_platform_schema():
    services = _compose()["services"]
    assert "platform-db-migrate" not in services
    for service in services.values():
        command = service.get("command", "")
        command = command if isinstance(command, str) else " ".join(command)
        assert "init_db.py" not in command
        assert "alembic" not in command.lower()
        assert service.get("environment", {}).get("DATABASE_ADMIN_URL", "") == ""
    assert "DATABASE_ADMIN_URL=" not in (ROOT / "MAPstore/.env.example").read_text().splitlines()


@pytest.mark.parametrize("legacy_pythonpath", [False, True])
def test_catalog_support_bootstrap_help_does_not_shadow_stdlib_platform(legacy_pythonpath):
    result = subprocess.run(
        [sys.executable, "thor/scripts/split_databases.py", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "ENV": "test", "NACOS_ENABLED": "false",
             "DATABASE_URL": "", "AGENT_CONTROL_DATABASE_URL": "",
             "ORDER_DATABASE_URL": "", "ERP_DATABASE_URL": "",
             "CATALOG_DATABASE_URL": "", "SUPPORT_DATABASE_URL": "",
             "PYTHONPATH": str(ROOT / "thor") if legacy_pythonpath else str(ROOT)},
    )
    assert result.returncode == 0, result.stderr
    assert "schema-verify" in result.stdout


def test_platform_image_services_override_legacy_pythonpath():
    services = _compose()["services"]
    for name in ("api", "catalog-support-bootstrap"):
        assert services[name]["environment"]["PYTHONPATH"] == "/srv"


@pytest.mark.parametrize("script", ["commerce_schema_release.py", "support_schema_release.py"])
def test_isolated_release_entrypoints_help_in_image_script_layout(tmp_path, script):
    # Reproduce the script placement used by the microservice Dockerfile. This
    # checks entrypoint imports with local dependencies, not a built image.
    script_dir = tmp_path / "backend" / "scripts"
    script_dir.mkdir(parents=True)
    entrypoint = script_dir / script
    shutil.copyfile(ROOT / "thor" / "scripts" / script, entrypoint)
    result = subprocess.run(
        [sys.executable, str(entrypoint), "--help"], cwd=tmp_path,
        capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT),
             "ENV": "test", "NACOS_ENABLED": "false", "DATABASE_URL": "",
             "AGENT_CONTROL_DATABASE_URL": "", "CATALOG_DATABASE_URL": "",
             "ORDER_DATABASE_URL": "", "ERP_DATABASE_URL": "", "SUPPORT_DATABASE_URL": ""},
    )
    assert result.returncode == 0, result.stderr
    assert "apply-and-verify" in result.stdout


def test_k8s_identity_bridge_matches_real_namespace_and_service_port():
    docs = _k8s()
    services = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Service"}
    for deployment in (d for d in docs if d["kind"] == "Deployment"
                       and d["metadata"]["name"] in BUSINESS_SERVICES):
        env = {v["name"]: v for v in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
        url = urlsplit(env["PLATFORM_SERVICE_URL"]["value"])
        assert url.hostname in services, "identity must resolve in the shop namespace"
        bridge = services[url.hostname]
        assert (url.port or 80) in [p["port"] for p in bridge["spec"]["ports"]]
    config = next(d for d in docs if d["kind"] == "ConfigMap"
                  and d["metadata"]["name"] == "shop-identity-proxy")
    nginx = config["data"]["default.conf"]
    thor_docs = yaml.safe_load_all((ROOT / "thor/deploy/k8s.yaml").read_text())
    authority = next(d for d in thor_docs if d and d["kind"] == "Service"
                     and d["metadata"]["name"] == "api")
    port = authority["spec"]["ports"][0]["port"]
    namespace = authority["metadata"]["namespace"]
    assert f"proxy_pass http://api.{namespace}.svc.cluster.local:{port};" in nginx
    # Keep the public Host (redirects/cookies) and the internal Host api
    # (TrustedHostMiddleware) instead of substituting the cross-namespace DNS.
    assert "proxy_set_header Host $http_host;" in nginx
    proxy = next(d for d in docs if d["kind"] == "Deployment"
                 and d["metadata"]["name"] == "shop-identity-proxy")
    assert proxy["spec"]["template"]["metadata"]["labels"].items() >= bridge["spec"]["selector"].items()
    container = proxy["spec"]["template"]["spec"]["containers"][0]
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert container["readinessProbe"]["httpGet"]["httpHeaders"] == [{"name": "Host", "value": "api"}]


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
    assert f"{missing}=" in sample
    result = _compose_config({**CONFIG_ONLY, missing: ""}, "--quiet")
    assert result.returncode != 0
    assert f"required variable {missing} is missing a value" in result.stderr


def test_configured_sample_resolves_dependency_and_shared_identity_contracts():
    result = _compose_config(CONFIG_ONLY, "--format", "json")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for service in services.values():
        assert set(service.get("depends_on", {})) <= services.keys()
    for key in ("REDIS_URL", "JWT_SECRET", "JWT_ACTIVE_KID", "JWT_KEYS", "INTERNAL_TOKEN"):
        assert all(services[name]["environment"][key] == services["api"]["environment"][key]
                   for name in BUSINESS_SERVICES)
    assert services["api"]["environment"]["JWT_KEYS"] == "{}"


def test_platform_entrypoint_import_and_readiness_binding_need_no_agent_url():
    # Real entrypoint import and DB binding, with no startup/network activity.
    # The route's dependency is stubbed only to observe the domain it requests;
    # this is unit evidence, not a deployed /readyz health check.
    result = subprocess.run([sys.executable, "-c", """
import asyncio
import platform as stdlib_platform
assert stdlib_platform.python_implementation()
import thor.platform.main as platform
from thor_platform import db
from thor_platform.db_bindings import PLATFORM, AGENT_CONTROL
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
