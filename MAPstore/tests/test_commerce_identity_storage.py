import ast
import importlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_identity_models_own_independent_metadata():
    path = ROOT / "MAPstore/identity/models.py"
    assert path.is_file(), "Commerce identity must own its SQLAlchemy models"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imports.append(node.module or "")
    assert not [name for name in imports
                if name.split(".", 1)[0] in {"thor", "thor.core"}]

    models = importlib.import_module("MAPstore.identity.models")
    assert models.Base.__module__ == "MAPstore.identity.models"
    assert all(table.metadata is models.Base.metadata
               for table in models.Base.metadata.tables.values())
    assert set(models.Base.metadata.tables) == {
        "tenants", "users", "tenant_members", "oauth_identities",
        "auth_sessions", "revoked_tokens",
    }


def test_identity_database_requires_its_owned_url_not_thor_database(monkeypatch):
    from MAPstore.core.config import CommerceSettings

    module = importlib.import_module("MAPstore.identity.database")
    monkeypatch.delenv("COMMERCE_IDENTITY_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://thor/db")
    settings = CommerceSettings(_env_file=None)
    with pytest.raises(RuntimeError, match="COMMERCE_IDENTITY_DATABASE_URL"):
        module.create_identity_engine(settings)


async def test_identity_database_uses_only_its_owned_url(monkeypatch):
    from MAPstore.core.config import CommerceSettings

    module = importlib.import_module("MAPstore.identity.database")
    monkeypatch.setenv(
        "COMMERCE_IDENTITY_DATABASE_URL",
        "postgresql+asyncpg://commerce-identity/db")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://thor/db")
    settings = CommerceSettings(_env_file=None)
    engine = module.create_identity_engine(settings)
    try:
        assert engine.url.host == "commerce-identity"
        assert engine.url.database == "db"
    finally:
        await engine.dispose()


def test_identity_has_an_independent_alembic_baseline(tmp_path):
    config = ROOT / "MAPstore/identity/alembic.ini"
    migration = (ROOT / "MAPstore/identity/alembic/versions/"
                 "20260926_0001_commerce_identity.py")
    assert config.is_file(), "Commerce identity needs its own Alembic config"
    assert migration.is_file(), "Commerce identity needs an owned initial revision"

    env = os.environ.copy()
    env["COMMERCE_IDENTITY_DATABASE_URL"] = (
        f"sqlite+aiosqlite:///{tmp_path / 'commerce_identity.db'}")
    env["DATABASE_URL"] = "postgresql+asyncpg://thor.invalid/platform"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(config), "upgrade", "head"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr

    drift = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(config), "check"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert drift.returncode == 0, drift.stdout + drift.stderr

    with sqlite3.connect(tmp_path / "commerce_identity.db") as db:
        tables = {row[0] for row in db.execute(
            "select name from sqlite_master where type='table'")}
    assert {"tenants", "users", "tenant_members", "oauth_identities",
            "auth_sessions", "revoked_tokens", "alembic_version"} <= tables
