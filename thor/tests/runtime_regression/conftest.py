"""Owner-only infrastructure for Thor runtime regressions.

No mixed legacy fixtures, Commerce metadata, or replacement production
providers are loaded. Each test owns distinct PLATFORM/AGENT_CONTROL files.
"""
import os

# Align with intelligence_regression's explicit collection defaults before
# importing Thor: inherited production/Nacos/DB settings must never be used.
# Function fixtures below replace these collection-only URLs with separate
# physical files and keep shared-database fallback disabled.
os.environ.update(
    ENV="test",
    NACOS_ENABLED="false",
    EVENT_BUS="redis",
    SANDBOX_BACKEND="local",
    THOR_AGENT_ENV="sim",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    AGENT_CONTROL_DATABASE_URL="sqlite+aiosqlite:///:memory:",
    DB_ALLOW_SHARED_FALLBACK="false",
    JWT_SECRET="test-secret-key-at-least-32-bytes-long!!",
    JWT_ACTIVE_KID="test",
    REQUIRE_EMAIL_CODE="false",
)

from contextlib import asynccontextmanager

import fakeredis.aioredis
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor.core import db as db_mod
from thor.core import redis_client as redis_mod
from thor.core.config import settings
from thor.core.db_base import Base
from thor.core.db_bindings import AGENT_CONTROL, LOGICAL_DBS, PLATFORM, TABLE_DB
from thor.domain import models as _models  # noqa: F401
from thor.domain import version_models as _version_models  # noqa: F401


@pytest.fixture(autouse=True)
def runtime_test_settings(tmp_path, monkeypatch):
    for name, value in {
        "ENV": "test",
        "NACOS_ENABLED": False,
        "THOR_AGENT_ENV": "sim",
        "EVENT_BUS": "redis",
        "SANDBOX_BACKEND": "local",
        "JWT_SECRET": "test-secret-key-at-least-32-bytes-long!!",
        "JWT_ACTIVE_KID": "test",
        "REQUIRE_EMAIL_CODE": False,
        "DB_ALLOW_SHARED_FALLBACK": False,
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'platform.db'}",
        "AGENT_CONTROL_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'agent_control.db'}",
        "AGENT_SERVICE_URL": "",
        "PLATFORM_SERVICE_URL": "",
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
async def redis(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    # Keep the real getter stable: routes import it once, and it must resolve
    # the current process-local client instead of retaining a fixture closure.
    monkeypatch.setattr(redis_mod, "redis_client", client)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def db_engines(runtime_test_settings, monkeypatch):
    assert set(LOGICAL_DBS) == {PLATFORM, AGENT_CONTROL}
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
                await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=tables))
        yield engines
    finally:
        for engine in engines.values():
            await engine.dispose()


@pytest.fixture
async def db_engine(db_engines):
    return db_engines[PLATFORM]


@pytest.fixture
async def db_session(db_engines):
    binds = {mapper.class_: db_engines[TABLE_DB[mapper.local_table.name]]
             for mapper in Base.registry.mappers}
    factory = async_sessionmaker(db_engines[PLATFORM], binds=binds, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture
async def client(redis, db_engines, monkeypatch):
    from thor.platform.main import app
    from thor.llm_runtime import budget as budget_mod

    monkeypatch.setattr(budget_mod, "redis_client", redis)
    # Only the real Thor application is reachable. Unexpected HTTP calls fail
    # instead of reaching configured external services from the test process.
    class OwnerTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.transport = httpx.ASGITransport(app=app)

        async def handle_async_request(self, request):
            if request.url.host != "thor-runtime-test":
                raise httpx.ConnectError("no owner test route for external host", request=request)
            return await self.transport.handle_async_request(request)

        async def aclose(self):
            await self.transport.aclose()

    transport = OwnerTransport()
    original_client = httpx.AsyncClient

    def owner_client(*args, **kwargs):
        kwargs.setdefault("transport", transport)
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", owner_client)
    async with original_client(transport=transport, base_url="http://thor-runtime-test") as caller:
        yield caller
