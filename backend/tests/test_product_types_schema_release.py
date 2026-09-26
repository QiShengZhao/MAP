"""Release guard and additive migration checks in disposable PostgreSQL databases."""
import os
import uuid
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable
from MAPstore.scripts.product_types_schema_release import COLUMNS, NEW_TABLES, Base, migrate, targets
from MAPstore.core.owned_schema import apply_owner_scoped_rls


def test_release_rejects_platform_connections(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql+asyncpg://secret@platform/platform')
    with pytest.raises(ValueError, match='dedicated'):
        targets(['catalog'])


@pytest.mark.parametrize('domain', ['catalog','order','erp'])
async def test_additive_owner_migration_replay(domain):
    url = os.getenv('COMMERCE_RECEIPT_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL')
    name = 'types_' + uuid.uuid4().hex
    admin = create_async_engine(url, isolation_level='AUTOCOMMIT')
    engine = None
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(text('SELECT 1 FROM pg_roles WHERE rolname=:role'), {'role':domain+'_runtime'})
            if not exists:
                await conn.execute(text(f'CREATE ROLE {domain}_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS'))
            await conn.execute(text(f'CREATE DATABASE {name}'))
        isolated = make_url(url).set(database=name)
        engine = create_async_engine(isolated)
        async with engine.begin() as conn:
            for table, columns in COLUMNS[domain].items():
                await conn.execute(CreateTable(Base.metadata.tables[table], include_foreign_key_constraints=[]))
                for column in columns:
                    await conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))
            await apply_owner_scoped_rls(conn, COLUMNS[domain])
            # Unmanaged legacy data must remain untouched.
            await conn.execute(text('CREATE TABLE erp_agent_release_sentinel (id integer PRIMARY KEY, value text)'))
            await conn.execute(text("INSERT INTO erp_agent_release_sentinel VALUES (1, 'unchanged')"))
            with pytest.raises(ValueError):
                await migrate(conn, domain, False)
        async with engine.begin() as conn:
            report = await migrate(conn, domain, True)
            assert report['verified'] and set(report['tables']) == set(COLUMNS[domain]) | set(NEW_TABLES[domain])
        async with engine.begin() as conn:
            assert (await migrate(conn, domain, True))['verified']
            assert (await migrate(conn, domain, False))['verified']
            assert await conn.scalar(text('SELECT value FROM erp_agent_release_sentinel')) == 'unchanged'
    finally:
        if engine: await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS {name} WITH (FORCE)'))
        await admin.dispose()
