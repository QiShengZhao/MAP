import ast
import importlib
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_redis_client_is_owned_and_has_no_thor_imports():
    path = ROOT / "MAPstore/core/redis_client.py"
    assert path.is_file(), "Commerce must own its Redis client"

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imports.append(node.module or "")

    assert not [name for name in imports
                if name.split(".", 1)[0] in {"thor", "thor.core"}]


def test_commerce_redis_requires_its_explicit_url(monkeypatch):
    from MAPstore.core.config import CommerceSettings

    monkeypatch.delenv("COMMERCE_REDIS_URL", raising=False)
    monkeypatch.setenv("REDIS_URL", "redis://thor-redis:6379/0")
    settings = CommerceSettings(_env_file=None)

    assert settings.COMMERCE_REDIS_URL == ""

    client_module = importlib.import_module("MAPstore.core.redis_client")
    with pytest.raises(RuntimeError, match="COMMERCE_REDIS_URL"):
        client_module.create_redis_client(settings)


def test_commerce_redis_client_uses_only_commerce_url(monkeypatch):
    from MAPstore.core.config import CommerceSettings

    monkeypatch.setenv("COMMERCE_REDIS_URL", "redis://commerce-cache:6379/3")
    monkeypatch.setenv("REDIS_URL", "redis://thor-redis:6379/0")
    settings = CommerceSettings(_env_file=None)

    client_module = importlib.import_module("MAPstore.core.redis_client")
    captured = {}

    def from_url(url, **kwargs):
        captured.update(url=url, kwargs=kwargs)
        return object()

    monkeypatch.setattr(client_module.redis, "from_url", from_url)
    client_module.create_redis_client(settings)

    assert captured == {
        "url": "redis://commerce-cache:6379/3",
        "kwargs": {"decode_responses": True, "max_connections": 50},
    }


def test_commerce_deployments_provide_owned_redis_setting():
    for filename in ("docker-compose.shop.yml", "docker-compose.yml"):
        services = yaml.safe_load((ROOT / filename).read_text())["services"]
        for name in ("shop-identity", "shop-catalog", "shop-order", "shop-support", "shop-erp"):
            env = services[name]["environment"]
            assert env["COMMERCE_REDIS_URL"] == "${COMMERCE_REDIS_URL:-redis://shop-identity-redis:6379/0}"
            assert "REDIS_URL" not in env
    deployments = [doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text())
        if doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] != "shop-gateway"]
    assert len(deployments) == 5
    for doc in deployments:
        env = {entry["name"]: entry for entry in doc["spec"]["template"]["spec"]["containers"][0]["env"]}
        assert "COMMERCE_REDIS_URL" in env
        assert "REDIS_URL" not in env
