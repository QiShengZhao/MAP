"""Persistent registered-signal state must be in the Thor migration chain."""
import ast
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


THOR = Path(__file__).resolve().parents[1]
TABLES = {"thor_connector_checkpoints", "thor_signal_observations"}


def test_connector_tables_are_authoritatively_registered_and_platform_owned():
    from thor.core.db_base import Base
    from thor.core.db_bindings import PLATFORM, TABLE_DB
    import thor.domain  # noqa: F401

    assert TABLES <= Base.metadata.tables.keys()
    assert {name: TABLE_DB.get(name) for name in TABLES} == {name: PLATFORM for name in TABLES}


def test_connector_migration_is_static_and_follows_authority_retirement():
    config = Config()
    config.set_main_option("script_location", str(THOR / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    head = scripts.get_revision(scripts.get_current_head())
    assert head.revision == "thor_0003"
    assert head.down_revision == "thor_0002"
    source = Path(head.path).read_text()
    tree = ast.parse(source)
    assert not any(isinstance(node, ast.ImportFrom) and (node.module or "").startswith("thor.")
                   for node in ast.walk(tree))
    for name in TABLES:
        assert name in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "WITH CHECK" in source
    assert "create_all" not in source
