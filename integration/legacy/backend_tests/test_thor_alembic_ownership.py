"""Thor's active Alembic environment must register only Thor metadata."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
ENV = ROOT / "thor/alembic/env.py"


def test_thor_alembic_environment_does_not_import_commerce_models():
    tree = ast.parse(ENV.read_text(encoding="utf-8"))
    targets = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            targets.append(node.module)
    assert not [target for target in targets
                if target == "MAPstore" or target.startswith("MAPstore.")]


def test_thor_alembic_target_metadata_is_the_thor_registry():
    source = ENV.read_text(encoding="utf-8")
    assert "from thor.core.db_base import Base" in source
    assert "target_metadata = Base.metadata" in source


def test_thor_platform_report_model_is_registered_for_alembic():
    tree = ast.parse(ENV.read_text(encoding="utf-8"))
    imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert any(node.module == "thor.domain" and any(
        alias.name == "report_models" for alias in node.names) for node in imports)
