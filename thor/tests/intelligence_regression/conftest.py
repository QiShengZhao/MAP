"""Isolated Thor test settings; never load the legacy mixed-service fixtures."""

import os

# Set these before importing Thor settings so collection cannot resolve a live
# Nacos endpoint or select a configured production database.
os.environ.update(
    ENV="test",
    NACOS_ENABLED="false",
    EVENT_BUS="redis",
    SANDBOX_BACKEND="local",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    AGENT_CONTROL_DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="false",
    JWT_SECRET="test-secret-key-at-least-32-bytes-long!!",
    JWT_ACTIVE_KID="test",
    REQUIRE_EMAIL_CODE="false",
)

from contextlib import asynccontextmanager

import fakeredis.aioredis
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.core import db as db_mod
from thor.core import redis_client as redis_mod
from thor.core.config import settings
from thor.core.db_base import Base
from thor.core.db_bindings import AGENT_CONTROL, LOGICAL_DBS, PLATFORM, TABLE_DB
from thor.domain import (  # noqa: F401 -- register only Thor metadata
    annotation_models, d5_roles, guard_models, lineage_models, models,
    preference_models, reward_models, rsi_models, version_models,
)


@pytest.fixture(autouse=True)
def intelligence_test_settings(tmp_path, monkeypatch):
    # Settings may already have been imported by another owner test folder.
    # Restore these per test as well as before collection, without touching a
    # configured external service or permitting shared-database fallback.
    for name, value in {
        "ENV": "test",
        "NACOS_ENABLED": False,
        "EVENT_BUS": "redis",
        "SANDBOX_BACKEND": "local",
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'platform.db'}",
        "AGENT_CONTROL_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'agent_control.db'}",
        "DB_ALLOW_SHARED_FALLBACK": False,
        "AGENT_SERVICE_URL": "",
        "PLATFORM_SERVICE_URL": "",
        "REQUIRE_EMAIL_CODE": False,
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
async def redis(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def get_redis():
        return client

    monkeypatch.setattr(redis_mod, "get_redis", get_redis)
    monkeypatch.setattr(redis_mod, "redis_client", client)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def db_engines(intelligence_test_settings, monkeypatch):
    assert set(LOGICAL_DBS) == {PLATFORM, AGENT_CONTROL}
    # Missing ownership must fail here rather than quietly assigning a foreign
    # table to PLATFORM. Commerce has its own Base and never enters this fixture.
    assert set(Base.metadata.tables) <= set(TABLE_DB)
    assert all(mapper.class_.__module__.startswith("thor.")
               for mapper in Base.registry.mappers)
    engines = {
        PLATFORM: create_async_engine(settings.DATABASE_URL),
        AGENT_CONTROL: create_async_engine(settings.AGENT_CONTROL_DATABASE_URL),
    }
    factories = {name: async_sessionmaker(engine, expire_on_commit=False)
                 for name, engine in engines.items()}
    monkeypatch.setattr(db_mod, "session_maker", lambda name: factories[name])
    monkeypatch.setattr(db_mod, "SessionLocal", factories[PLATFORM])

    @asynccontextmanager
    async def session_factory():
        async with factories[PLATFORM]() as session:
            yield session

    monkeypatch.setattr(db_mod, "session_factory", session_factory)
    try:
        for name, engine in engines.items():
            tables = [table for table in Base.metadata.sorted_tables
                      if TABLE_DB[table.name] == name]
            async with engine.begin() as connection:
                await connection.run_sync(
                    lambda conn: Base.metadata.create_all(conn, tables=tables))
        yield engines
    finally:
        for engine in engines.values():
            await engine.dispose()


@pytest.fixture
async def db_engine(db_engines):
    return db_engines[PLATFORM]


@pytest.fixture
async def db_session(db_engines):
    # Explicit test setup can span both Thor owners, but the model's registry
    # decides its physical database. Runtime factories above remain owner-only.
    binds = {mapper.class_: db_engines[TABLE_DB[mapper.local_table.name]]
             for mapper in Base.registry.mappers}
    factory = async_sessionmaker(db_engines[PLATFORM], binds=binds,
                                 expire_on_commit=False)
    async with factory() as session:
        yield session
