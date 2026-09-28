"""Real PG16 row-lock gate; the SQLite race remains explicitly unverified."""

import asyncio
import subprocess
import time
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.core.db_base import Base
from thor.core.db_bindings import PLATFORM, TABLE_DB
from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                Run, RunEvent, Session, Tenant, Workspace)
from thor.tests.runtime_regression import test_execution_waits as original


def _docker(*arguments):
    return subprocess.run(["docker", *arguments], check=True, capture_output=True,
                          text=True, timeout=30).stdout.strip()


@pytest.fixture
async def db_engine(runtime_test_settings):
    """Own a fresh cached PG16 instance, never an externally supplied URL."""
    token = uuid4().hex
    label = "thor.runtime-rowlock-fixture"
    user = "thor_rowlock_fixture"
    container = _docker(
        "create", "--pull=never", "--name", "thor-rowlock-" + token,
        "--label", label + "=" + token,
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
        "--env", "POSTGRES_USER=" + user,
        "--env", "POSTGRES_DB=thor_runtime_rowlock",
        "--env", "POSTGRES_INITDB_ARGS=--encoding=UTF8 --no-locale",
        "--publish", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:rw",
        "postgres:16",
    )
    assert len(container) == 64 and all(char in "0123456789abcdef" for char in container)
    engine = None
    try:
        _docker("start", container)
        binding = _docker("port", container, "5432/tcp")
        assert binding.startswith("127.0.0.1:") and "\n" not in binding, binding
        port = int(binding.rsplit(":", 1)[1])
        assert 0 < port <= 65535
        engine = create_async_engine(URL.create(
            "postgresql+asyncpg", username=user, host="127.0.0.1", port=port,
            database="thor_runtime_rowlock"), connect_args={"timeout": 2})

        # Probe the published TCP endpoint, not a Unix socket or initdb's
        # transient server. Neither unavailable Docker nor startup failure skips.
        deadline = time.monotonic() + 45
        while True:
            try:
                async with engine.connect() as connection:
                    version = await connection.scalar(text(
                        "SELECT current_setting('server_version_num')::integer"))
                assert 160000 <= version < 170000, "row-lock gate requires PostgreSQL 16"
                break
            except (OSError, TimeoutError, asyncpg.PostgresError, SQLAlchemyError):
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.1)

        # Real Thor tables and their actual PK/FK/check/unique constraints.
        # Only PLATFORM tables needed by this race and event persistence exist.
        tables = [model.__table__ for model in (
            Tenant, Workspace, Session, Run, RunEvent, ExecutionInvocation,
            ExecutionDispatchOutbox, ExecutionWait)]
        assert all(TABLE_DB[table.name] == PLATFORM for table in tables)
        async with engine.begin() as connection:
            await connection.run_sync(lambda db: Base.metadata.create_all(db, tables=tables))
        yield engine
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            ownership = _docker("inspect", container, "--format",
                                '{{index .Config.Labels "thor.runtime-rowlock-fixture"}}')
            assert ownership == token, "refuse cleanup of an unowned row-lock container"
            _docker("rm", "--force", "--volumes", container)


@pytest.fixture
async def db_session(db_engine, redis, monkeypatch):
    from thor.execution import runner as runner_mod

    # Retain the owner suite's existing fakeredis infrastructure; database
    # locking, commits, event rows and all three contenders stay real.
    monkeypatch.setattr(runner_mod, "redis_client", redis)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        # SQLite's old seed did not enforce these real ancestor foreign keys.
        session.add(Tenant(id="tenant-1", name="Row-lock fixture", slug="row-lock-fixture"))
        await session.flush()
        session.add(Workspace(id="workspace-1", tenant_id="tenant-1", name="Row-lock fixture"))
        await session.commit()
        yield session


@pytest.mark.asyncio
async def test_agent_finalize_timeout_and_cancel_race_does_not_deadlock(
        db_session, db_engine):
    assert db_engine.dialect.name == "postgresql", "row-lock gate requires real PostgreSQL"
    await original.test_agent_finalize_timeout_and_cancel_race_does_not_deadlock(
        db_session, db_engine)
