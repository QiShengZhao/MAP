"""Identity service images and deployment belong entirely to Commerce."""
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_identity_image_is_standalone_and_contains_its_migrations():
    dockerfile = ROOT / "MAPstore/identity/Dockerfile"
    assert dockerfile.is_file(), "Commerce identity needs its own image"
    source = dockerfile.read_text()
    assert "MAPstore/identity" in source
    assert "MAPstore/core" in source
    assert "alembic upgrade head" not in source
    assert "thor/" not in source
    assert "thor.core" not in source


def test_default_identity_service_owns_its_database_redis_and_schema_job():
    compose = yaml.safe_load((ROOT / "docker-compose.shop.yml").read_text())
    services = compose["services"]
    identity = services["shop-identity"]
    assert not identity.get("profiles")
    assert identity["build"]["dockerfile"] == "MAPstore/identity/Dockerfile"
    assert identity["environment"]["SERVICE_ROLE"] == "commerce-identity"
    assert identity["environment"]["COMMERCE_IDENTITY_DATABASE_URL"]
    assert identity["environment"]["COMMERCE_REDIS_URL"]
    assert identity["environment"]["COMMERCE_JWT_KEYS"]
    assert "commerce-identity-schema-release" in identity["depends_on"]
    assert services["api"]["depends_on"]["shop-identity"] == {"condition": "service_healthy"}
    assert services["api"]["environment"]["COMMERCE_IDENTITY_URL"] == "${COMMERCE_IDENTITY_URL:-http://shop-identity:8000}"
    for name in ("shop-identity-db", "shop-identity-redis",
                 "commerce-identity-schema-release"):
        assert not services[name].get("profiles")
    assert "commerce_identity_runtime" in identity["environment"]["COMMERCE_IDENTITY_DATABASE_URL"]
    assert services["commerce-identity-schema-release"]["environment"] == {
        "COMMERCE_IDENTITY_DATABASE_URL": "${COMMERCE_IDENTITY_DATABASE_ADMIN_URL:?Commerce identity migration-owner URL is required}"}


def test_kubernetes_identity_deployment_and_migration_are_commerce_owned():
    docs = [doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text()) if doc]
    identity = next(doc for doc in docs if doc.get("kind") == "Deployment"
                    and doc["metadata"]["name"] == "shop-identity")
    job = next(doc for doc in docs if doc.get("kind") == "Job"
               and doc["metadata"]["name"] == "commerce-identity-schema-release")
    for resource in (identity, job):
        assert resource["metadata"]["namespace"] == "shop"
        container = resource["spec"].get("template", {}).get("spec", {}).get("containers", [])[0]
        assert "thor" not in container["image"]
        secret_names = {entry.get("valueFrom", {}).get("secretKeyRef", {}).get("name")
                        for entry in container.get("env", [])}
        assert "commerce-identity-env" in secret_names
    deployment_container = identity["spec"]["template"]["spec"]["containers"][0]
    assert deployment_container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    command = job["spec"]["template"]["spec"]["containers"][0]["command"]
    assert any("alembic.ini" in argument for argument in command)
    assert command[-2:] == ["upgrade", "head"]
