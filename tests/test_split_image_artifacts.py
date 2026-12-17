"""Check real Docker COPY trees without needing Docker or a network pull."""
from __future__ import annotations

import ast
from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import shlex
import shutil
import subprocess
import sys

import pytest
from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]
MICROSERVICE = "MAPstore/services/Dockerfile.microservice"


@dataclass
class ImageTree:
    workdir: PurePosixPath = PurePosixPath("/")
    files: dict[PurePosixPath, Path] = field(default_factory=dict)
    requirement_files: dict[PurePosixPath, Path] = field(default_factory=dict)
    distributions: set[str] = field(default_factory=set)


def image_trees(dockerfile: str, service: str = "shop_catalog") -> dict[str, ImageTree]:
    """Interpret local COPY, inherited WORKDIR and intermediate-stage removal."""
    stages = {}
    tree = ImageTree()
    source = (ROOT / dockerfile).read_text().replace("\\\n", " ")
    for line in source.splitlines():
        words = shlex.split(line, comments=True)
        if not words:
            continue
        operation = words[0].upper()
        words = [word.replace("${SERVICE}", service) for word in words]
        if operation == "FROM":
            inherited = stages.get(words[1], ImageTree())
            tree = ImageTree(inherited.workdir, dict(inherited.files),
                             dict(inherited.requirement_files), set(inherited.distributions))
            stages[words[3] if len(words) > 3 else "final"] = tree
        elif operation == "WORKDIR":
            tree.workdir = tree.workdir / words[1]
        elif operation == "COPY":
            destination = tree.workdir / words[-1]
            if words[1].startswith("--from="):
                origin = stages[words[1].split("=", 1)[1]]
                prefix = PurePosixPath(words[2])
                for path, host_path in origin.files.items():
                    if path.is_relative_to(prefix):
                        tree.files[destination / path.relative_to(prefix)] = host_path
                continue
            for name in words[1:-1]:
                host_path = ROOT / name
                assert host_path.exists(), f"missing COPY source: {name}"
                if host_path.is_dir():
                    for child in host_path.rglob("*.py"):
                        tree.files[destination / child.relative_to(host_path)] = child
                elif host_path.suffix in {".py", ".sh", ".txt"}:
                    target = (destination / host_path.name
                              if len(words) > 3 or words[-1].endswith("/") else destination)
                    if host_path.suffix in {".py", ".sh"}:
                        tree.files[target] = host_path
                    else:
                        tree.requirement_files[target] = host_path
        elif operation == "RUN" and words[1:3] == ["pip", "install"]:
            arguments = iter(words[3:])
            requirements = []
            for argument in arguments:
                if argument == "-r":
                    path = tree.workdir / next(arguments)
                    requirements.extend(tree.requirement_files[path].read_text().splitlines())
                elif not argument.startswith("-"):
                    requirements.append(argument)
            for requirement in requirements:
                if requirement.strip() and not requirement.lstrip().startswith("#"):
                    tree.distributions.add(Requirement(requirement).name.lower().replace("_", "-"))
        elif operation == "RUN" and words[1:3] == ["rm", "-f"]:
            for name in words[3:]:
                tree.files.pop(tree.workdir / name, None)
    return stages


def repository_module(module: str) -> Path | None:
    path = ROOT.joinpath(*module.split("."))
    for candidate in (path.with_suffix(".py"), path / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def image_module(tree: ImageTree, prefix: str, module: str) -> Path | None:
    path = PurePosixPath(prefix).joinpath(*module.split("."))
    return tree.files.get(path.with_suffix(".py")) or tree.files.get(path / "__init__.py")


def imports(source: Path, module: str, *, lazy: bool = False):
    package = module.split(".") if source.name == "__init__.py" else module.split(".")[:-1]
    pending = list(ast.parse(source.read_text(), filename=str(source)).body)
    while pending:
        node = pending.pop()
        if not lazy and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Import):
            for name in node.names:
                yield name.name
        elif isinstance(node, ast.ImportFrom):
            parts = package[:len(package) - node.level + 1] if node.level else []
            parts += node.module.split(".") if node.module else []
            base = ".".join(parts)
            yield base
            for name in node.names:
                child = base + "." + name.name
                if repository_module(child):
                    yield child
        else:
            pending.extend(ast.iter_child_nodes(node))


def missing_imports(tree: ImageTree, prefix: str, seeds: list[str], *, lazy=False):
    pending = deque((seed, [seed]) for seed in seeds)
    seen, missing = set(), []
    while pending:
        module, chain = pending.popleft()
        if module in seen:
            continue
        seen.add(module)
        source = image_module(tree, prefix, module)
        if source is None:
            missing.append(" -> ".join(chain))
            continue
        for target in imports(source, module, lazy=lazy):
            if target.startswith("MAPstore.") and repository_module(target):
                pending.append((target, chain + [target]))
    return missing


def test_flink_image_packages_entrypoint_and_job_from_thor():
    tree = image_trees("thor/flink/Dockerfile")["final"]
    for destination in ("/opt/flink/configure-flink.sh", "/opt/jobs/risk_job.py",
                        "/opt/jobs/metrics_transform.py"):
        target = PurePosixPath(destination)
        assert tree.files[target] == ROOT / "thor/flink" / target.name


@pytest.mark.parametrize("service", ["shop_catalog", "shop_order", "shop_support", "shop_erp"])
def test_business_image_startup_ast_import_closure(service):
    tree = image_trees(MICROSERVICE, service)[service]
    assert all(source.is_relative_to(ROOT / "MAPstore") for source in tree.files.values())
    missing = missing_imports(tree, "/srv/backend", [f"MAPstore.services.{service}.main"])
    assert not missing, "Missing Docker COPY imports:\n" + "\n".join(missing)


def test_catalog_patrol_lazy_imports_are_packaged():
    tree = image_trees(MICROSERVICE)["shop_catalog"]
    missing = missing_imports(tree, "/srv/backend",
                              ["MAPstore.backend.platform_services.shop_automation"], lazy=True)
    assert not missing, "Missing patrol imports:\n" + "\n".join(missing)


@pytest.mark.parametrize("service", ["shop_catalog", "shop_order", "shop_support", "shop_erp"])
def test_business_image_installs_commerce_token_verifier_dependency(service):
    tree = image_trees(MICROSERVICE, service)[service]
    assert "pyjwt" in tree.distributions


@pytest.mark.parametrize("dockerfile,stage", [
    (MICROSERVICE, "shop_order"),
    ("MAPstore/scripts/Dockerfile.catalog-support", "final"),
])
def test_adoption_carrier_installs_real_synchronous_postgresql_driver(dockerfile, stage):
    tree = image_trees(dockerfile, "shop_order")[stage]
    assert {"asyncpg", "psycopg2-binary", "sqlalchemy", "alembic"} <= tree.distributions


@pytest.mark.parametrize("dockerfile,stage,prefix", [
    (MICROSERVICE, "shop_order", "/srv/backend"),
    ("MAPstore/scripts/Dockerfile.catalog-support", "final", "/srv/commerce"),
    ("MAPstore/identity/Dockerfile", "final", "/srv"),
])
def test_schema_and_identity_image_ast_import_closure(dockerfile, stage, prefix):
    tree = image_trees(dockerfile, "shop_order")[stage]
    seeds = (["MAPstore.identity.app", "MAPstore.identity.migrate", "MAPstore.identity.alembic.env"]
             if "identity" in dockerfile else
             ["MAPstore.migrations.env", "MAPstore.scripts.commerce_migration_baselines"])
    missing = missing_imports(tree, prefix, seeds)
    assert not missing, "Missing release imports:\n" + "\n".join(missing)


def pruned_tree(tmp_path: Path, tree: ImageTree, prefix: str) -> Path:
    """Only copied Python source can be imported by the isolated child."""
    destination = tmp_path / "image"
    for path, source in tree.files.items():
        if path.is_relative_to(prefix):
            target = destination / path.relative_to(prefix)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    return destination


@pytest.mark.parametrize("owner", ["order", "erp", "catalog", "support"])
def test_owner_migration_cli_renders_from_its_pruned_image(tmp_path, owner):
    if owner in {"order", "erp"}:
        tree = image_trees(MICROSERVICE, "shop_order")["shop_order"]
        prefix = "/srv/backend"
        assert not any("/services/shop_catalog/" in str(path) for path in tree.files)
    else:
        tree = image_trees("MAPstore/scripts/Dockerfile.catalog-support")["final"]
        prefix = "/srv/commerce"
    source_root = pruned_tree(tmp_path, tree, prefix)
    # Offline SQL never opens this explicit, single-owner test connection URL.
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "SYSTEMROOT"}}
    env.update(PYTHONDONTWRITEBYTECODE="1", COMMERCE_MIGRATION_DOMAIN=owner,
               **{f"{owner.upper()}_DATABASE_ADMIN_URL":
                  f"postgresql+asyncpg://migration_owner@127.0.0.1/isolated_{owner}"})
    script = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
              "sys.argv[0]='commerce_migrate'; "
              "from MAPstore.scripts.commerce_migration_baselines import _owner_tables; "
              "assert _owner_tables()[sys.argv[1]]; "
              "runpy.run_module('MAPstore.scripts.commerce_migrate', run_name='__main__')")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(source_root),
                             owner, "upgrade", "--sql"], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr[-5000:]
    assert "CREATE TABLE" in result.stdout
    assert f"commerce_{owner}_0001" in result.stdout


def test_copy_parser_preserves_workdir_and_erp_source_exclusion():
    stages = image_trees(MICROSERVICE, "shop_erp")
    erp = stages["shop_erp"]
    assert erp.workdir == PurePosixPath("/srv/backend")
    assert image_module(erp, "/srv/backend", "MAPstore.services.shop_erp.main")
    assert not any(path.name == "agent_executor.py" for path in erp.files)


def test_seller_cutover_carrier_has_minimal_commerce_identity_import_closure():
    tree = image_trees("MAPstore/scripts/Dockerfile.catalog-support")["final"]
    missing = missing_imports(tree, "/srv/commerce", [
        "MAPstore.scripts.migrate_seller_shops", "MAPstore.identity.migrate",
        "MAPstore.identity.tokens",
    ], lazy=True)
    assert not missing, "Missing cutover imports:\n" + "\n".join(missing)
    identity = PurePosixPath("/srv/commerce/MAPstore/identity")
    assert {path.relative_to(identity).as_posix() for path in tree.files
            if path.is_relative_to(identity)} == {
        "__init__.py", "migrate.py", "models.py", "tokens.py",
    }
    assert all(source.is_relative_to(ROOT / "MAPstore") for source in tree.files.values())
    assert {"email-validator", "passlib", "bcrypt", "pyjwt", "asyncpg", "sqlalchemy"} <= tree.distributions
    order = image_trees(MICROSERVICE, "shop_order")["shop_order"]
    assert image_module(order, "/srv/backend", "MAPstore.identity.models") is None
    assert image_module(order, "/srv/backend", "MAPstore.identity.migrate") is None


@pytest.mark.parametrize("dockerfile,prefix,module,arguments", [
    ("MAPstore/identity/Dockerfile", "/srv", "MAPstore.identity.migrate",
     ("--source-url", "--target-url", "--manifest")),
    ("MAPstore/scripts/Dockerfile.catalog-support", "/srv/commerce",
     "MAPstore.identity.migrate", ("--source-url", "--target-url", "--manifest")),
    ("MAPstore/scripts/Dockerfile.catalog-support", "/srv/commerce",
     "MAPstore.scripts.migrate_seller_shops",
     ("--source-url", "--catalog-url", "--identity-url", "--manifest", "--apply")),
])
def test_cutover_cli_help_from_pruned_commerce_image(tmp_path, dockerfile, prefix, module, arguments):
    tree = image_trees(dockerfile)["final"]
    source_root = pruned_tree(tmp_path, tree, prefix)
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "SYSTEMROOT"}}
    script = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
              "module=sys.argv.pop(1); sys.argv[0]=module; "
              "runpy.run_module(module, run_name='__main__')")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(source_root),
                             module, "--help"], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr[-5000:]
    assert all(argument in result.stdout for argument in arguments), result.stdout


@pytest.mark.parametrize("owner", ["order", "erp", "catalog", "support"])
def test_owner_frozen_release_contract_from_pruned_image(tmp_path, owner):
    if owner in {"order", "erp"}:
        tree = image_trees(MICROSERVICE, "shop_order")["shop_order"]
        prefix = "/srv/backend"
    else:
        tree = image_trees("MAPstore/scripts/Dockerfile.catalog-support")["final"]
        prefix = "/srv/commerce"
    source_root = pruned_tree(tmp_path, tree, prefix)
    # Exercise real late-bound policy/audit/revision imports without a DB or
    # allowing the repository checkout to fill an absent Docker COPY.
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from MAPstore.scripts.commerce_adopt import load_contract
from MAPstore.scripts.commerce_migrate import verify_owner_policy_security
from MAPstore.core.owned_schema import runtime_role_issues, owner_scoped_rls_issues
from MAPstore.scripts.commerce_revision_schema import revision_metadata
owner = sys.argv[2]
current = load_contract(owner)
frozen = load_contract(owner, revision=current.target_revision)
assert current.owner == frozen.owner == owner
assert set(current.metadata.tables) == set(frozen.metadata.tables)
assert frozen.runtime_roles[0] == owner + '_runtime'
"""
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "SYSTEMROOT"}}
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(source_root), owner],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-5000:]
