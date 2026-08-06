from pathlib import Path


MIGRATION = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "20260806_0022_agent_memory_compat.py"
)


def test_agent_memory_compatibility_view_maps_to_memory_items():
    migration = MIGRATION.read_text(encoding="utf-8")

    assert "CREATE OR REPLACE VIEW agent_memory AS" in migration
    assert "SELECT * FROM memory_items" in migration
    assert "DROP VIEW IF EXISTS agent_memory" in migration
