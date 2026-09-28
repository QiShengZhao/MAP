"""Commerce schema release tools must ship from the Commerce source tree."""

import ast
import importlib
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
EXPECTED_COMMAND = ["python", "-m", "MAPstore.scripts.commerce_release",
                    "apply-and-verify", "--owners", "order", "erp"]


def test_commerce_release_modules_are_owned_by_commerce():
    for name in ("commerce_release", "commerce_schema_release", "product_types_schema_release"):
        module = importlib.import_module(f"MAPstore.scripts.{name}")
        assert Path(module.__file__).is_relative_to(ROOT / "MAPstore")
    rls = importlib.import_module("MAPstore.core.owned_schema")
    assert Path(rls.__file__).is_relative_to(ROOT / "MAPstore")


def test_commerce_release_runners_do_not_import_thor_code():
    for name in ("commerce_release", "commerce_schema_release", "product_types_schema_release"):
        source = ROOT / "MAPstore" / "scripts" / f"{name}.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        imports = [node.module or "" for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom)]
        imports += [alias.name for node in ast.walk(tree)
                    if isinstance(node, ast.Import) for alias in node.names]
        # The shared kernel/Base is a separate migration; this slice removes
        # Commerce release ownership from Thor's application package.
        assert not any(value == "thor" or value.startswith("thor.")
                       for value in imports)


def test_commerce_release_image_and_deploy_commands_use_commerce_owner():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    order_stage = dockerfile.split("FROM shop_runtime AS shop_order", 1)[1]
    assert "COPY MAPstore/scripts/" in order_stage
    assert "COPY MAPstore/scripts /srv/backend/MAPstore/scripts" in order_stage
    assert (ROOT / "MAPstore/scripts/commerce_release.py").is_file()
    assert (ROOT / "MAPstore/scripts/commerce_schema_release.py").is_file()
    assert "COPY MAPstore/core/" in dockerfile
    assert "MAPstore/core/owned_schema.py" in dockerfile
    assert "COPY thor/scripts/commerce_schema_release.py" not in dockerfile
    assert "COPY thor/platform/infra/__init__.py thor/platform/infra/owned_schema.py" not in dockerfile
    for relative in ("docker-compose.yml", "docker-compose.shop.yml"):
        services = yaml.safe_load((ROOT / relative).read_text())["services"]
        assert services["commerce-schema-release"]["command"] == EXPECTED_COMMAND
    docs = list(yaml.safe_load_all((ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text()))
    job = next(item for item in docs if item and item.get("kind") == "Job"
               and item["metadata"]["name"] == "commerce-schema-release")
    assert job["spec"]["template"]["spec"]["containers"][0]["command"] == EXPECTED_COMMAND
