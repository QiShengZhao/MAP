import pytest

from MAPstore.scripts.commerce_release import release_commands


def test_release_migrations_precede_hardening_and_isolate_admin_credentials():
    env = {"CATALOG_DATABASE_ADMIN_URL":"postgresql+asyncpg://c@db/catalog",
           "SUPPORT_DATABASE_ADMIN_URL":"postgresql+asyncpg://s@db/support"}
    commands = release_commands(("catalog", "support"), env)
    assert commands[0][0][-2:] == ["catalog", "upgrade"]
    assert commands[1][0][-2:] == ["support", "upgrade"]
    assert "SUPPORT_DATABASE_ADMIN_URL" not in commands[0][1]
    assert "CATALOG_DATABASE_ADMIN_URL" not in commands[1][1]
    assert commands[2][0][-2:] == ["MAPstore.scripts.catalog_support_schema_release", "apply-and-verify"]


def test_release_rejects_injected_thor_or_extra_owner_credentials():
    env = {"CATALOG_DATABASE_ADMIN_URL":"postgresql+asyncpg://c@db/catalog",
           "SUPPORT_DATABASE_ADMIN_URL":"postgresql+asyncpg://s@db/support"}
    for key in ("DATABASE_URL", "COMMERCE_IDENTITY_DATABASE_URL", "ORDER_DATABASE_ADMIN_URL"):
        with pytest.raises(ValueError):
            release_commands(("catalog", "support"), {**env, key:"postgresql+asyncpg://unsafe@db/foreign"})
