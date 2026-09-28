"""Regression gates for the migrated suite's owner-only infrastructure."""
from pathlib import Path
import os
import subprocess
import sys

import pytest
from sqlalchemy import inspect, text

from thor.core.db_base import Base
from thor.core.db_bindings import AGENT_CONTROL, PLATFORM, TABLE_DB
from thor.tests.runtime_regression import test_engine_purity as purity


def test_collection_overrides_external_settings_before_thor_imports():
    inherited = dict(os.environ)
    inherited.update(ENV="production", NACOS_ENABLED="true",
                     DATABASE_URL="postgresql+asyncpg://test:test@external.invalid/platform",
                     AGENT_CONTROL_DATABASE_URL="postgresql+asyncpg://test:test@external.invalid/control",
                     DB_ALLOW_SHARED_FALLBACK="true")
    script = """
import importlib.abc
import os
import runpy
import sys
class BeforeThorInfrastructure(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"thor.core.db", "thor.core.config"}:
            assert os.environ["ENV"] == "test", "unsafe ENV before owner infrastructure import"
            assert os.environ["NACOS_ENABLED"] == "false", "unsafe Nacos before owner infrastructure import"
            assert os.environ["DATABASE_URL"].startswith("sqlite+aiosqlite:///")
            assert os.environ["AGENT_CONTROL_DATABASE_URL"].startswith("sqlite+aiosqlite:///")
            assert os.environ["DB_ALLOW_SHARED_FALLBACK"] == "false"
        return None
sys.meta_path.insert(0, BeforeThorInfrastructure())
runpy.run_path("thor/tests/runtime_regression/conftest.py")
from thor.core.config import settings
assert settings.ENV == "test" and settings.NACOS_ENABLED is False
assert settings.DATABASE_URL.startswith("sqlite+aiosqlite:///")
assert settings.AGENT_CONTROL_DATABASE_URL.startswith("sqlite+aiosqlite:///")
assert settings.DB_ALLOW_SHARED_FALLBACK is False
"""
    result = subprocess.run([sys.executable, "-c", script], env=inherited,
                            cwd=Path(__file__).resolve().parents[3],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


async def test_runtime_fixtures_use_distinct_physical_owner_databases(db_engines):
    assert set(db_engines) == {PLATFORM, AGENT_CONTROL}
    paths = []
    for owner, engine in db_engines.items():
        async with engine.connect() as connection:
            rows = (await connection.execute(text("PRAGMA database_list"))).all()
            actual = Path(next(row[2] for row in rows if row[1] == "main"))
            paths.append(actual.stat())
            expected = {table.name for table in Base.metadata.tables.values()
                        if TABLE_DB[table.name] == owner}
            tables = set(await connection.run_sync(lambda db: inspect(db).get_table_names()))
            assert tables == expected
    assert (paths[0].st_dev, paths[0].st_ino) != (paths[1].st_dev, paths[1].st_ino)


@pytest.mark.parametrize("fixture_round", [1, 2])
async def test_auth_uses_current_fixture_redis_not_a_previous_client(client, redis,
                                                                  fixture_round):
    from thor.platform.api import routes_auth

    assert await routes_auth.get_redis() is redis


@pytest.mark.parametrize("number,line,accepted", [
    (137, "source_fingerprint: str", True),
    (138, "source_fingerprint: str", False),
    (137, "source_fingerprint = erp_record", False),
    (137, "source_fingerprint = commerce_record", False),
    (137, "source_fingerprint = shop_record", False),
    (137, "source_log_excerpt: str", False),
])
def test_fingerprint_allowlist_remains_exact_and_domain_free(tmp_path, monkeypatch,
                                                         number, line, accepted):
    engine = tmp_path / "engine"
    source = engine / "rsi" / "memory_rag_optimization_seam.py"
    source.parent.mkdir(parents=True)
    source.write_text("\n" * (number - 1) + line + "\n", encoding="utf-8")
    monkeypatch.setattr(purity, "ENGINE_ROOT", engine)
    if accepted:
        purity.test_no_unallowlisted_domain_literals_in_engine()
    else:
        with pytest.raises(AssertionError, match="NOT in ALLOWLIST"):
            purity.test_no_unallowlisted_domain_literals_in_engine()
