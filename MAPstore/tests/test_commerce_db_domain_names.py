"""Commerce service DB names must not be imported from Thor's mixed registry."""

import ast
import importlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOMAINS = {"CATALOG", "ORDER", "SUPPORT", "ERP"}


def test_commerce_domain_names_have_local_owner():
    module = importlib.import_module("MAPstore.core.db_bindings")
    assert {name: getattr(module, name) for name in DOMAINS} == {
        "CATALOG": "catalog", "ORDER": "order", "SUPPORT": "support", "ERP": "erp",
    }
    source = Path(module.__file__).read_text()
    tree = ast.parse(source)
    imports = [node.module or "" for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    imports += [alias.name for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names]
    assert not any(name == "thor" or name.startswith(("thor.", "thor.core"))
                   for name in imports)


def test_commerce_services_do_not_import_only_domain_names_from_mixed_registry():
    offenders = []
    for directory in (ROOT / "MAPstore/services",
                      ROOT / "MAPstore/backend/platform_services"):
        for path in directory.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.module != "thor.core.db_bindings":
                    continue
                names = {alias.name for alias in node.names}
                if names and names <= DOMAINS:
                    offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders


def test_commerce_image_carries_local_domain_names():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/core/db_bindings.py" in dockerfile
    assert "/srv/backend/MAPstore/core/" in dockerfile


def test_commerce_image_carries_owned_configuration_and_nacos_runtime():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    for source in (
            "MAPstore/core/config.py",
            "MAPstore/core/nacos_client.py",
            "MAPstore/core/nacos_registry.py"):
        assert source in dockerfile
