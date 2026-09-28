import os

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="test-secret-key-at-least-32-bytes-long!!",
    JWT_ACTIVE_KID="test",
    COMMERCE_AFTER_SALES_HMAC_KEY="test-commerce-after-sales-key-at-least-32-bytes",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    # Explicitly opt into the single-database compatibility mode for tests.
    DB_ALLOW_SHARED_FALLBACK="true",
    # Endpoint integration tests run without Doris. Keep Data API enabled so
    # Registry resolution is exercised, while explicitly opting into the
    # documented PG rollback path when the analytics warehouse is absent.
    ANALYTICS_PG_FALLBACK_ENABLED="true",
    REQUIRE_EMAIL_CODE="false",   # 存量用例不依赖验证码；OTP 专项测试单独开启
    STRIPE_SHOP_KEY="sk_test_pytest",
)

import pytest
from contextlib import asynccontextmanager

try:
    import fakeredis.aioredis
except ImportError:
    fakeredis = None

import httpx
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from thor.core.db_base import Base
from MAPstore.core.db_base import Base as CommerceBase
from MAPstore.core.db_bindings import TABLE_DB as COMMERCE_TABLE_DB
from MAPstore.backend.domain import (  # noqa: E402,F401
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, content_product_models, d3_inventory_integrity,
    d4_openapi_models, d6_data_transfer, e1_notifications, e2_customers,
    e3_b2b, e4_apac, erp_models, fulfillment_saga_models, order_event_models,
    order_models, support_models,
)
from thor.domain import models as agent_models  # noqa: E402,F401
# Agent 版本表不在共享 ``app.domain`` 初始化时自动加载，以免
# MAPstore 微服务反向激活 Agent 副作用。测试套件同时覆盖平台与
# Agent，必须在 create_all 之前显式登记这些表，否则测试顺序会导致
# 监听器已激活但 workflow_versions 尚未建表。
from thor.domain import version_models as _version_models  # noqa: E402, F401


@pytest.fixture(scope="session", autouse=True)
def _dispose_app_engines():
    """会话结束时关掉 app 模块级 engine，否则整个 pytest 进程退不出去。

    ``thor.core/db.py`` 在 **import 时**就建了 ``engine``（测试环境指向
    sqlite+aiosqlite:///:memory:），``session_maker()`` 还会按逻辑库另建几个。
    aiosqlite 的 ``Connection`` 是 ``threading.Thread`` 子类且**非守护**，只有
    ``close()`` 才会让 worker 线程退出。没人 dispose 这些 engine，线程就一直
    活着，主线程于是永远卡在 ``threading._shutdown`` 的 join 上——症状是测试
    全部跑完、覆盖率与告警都打印了，唯独最后那行 ``=== N passed ===`` 永不
    出现，进程零 CPU 挂死（CI 里会一路挂到超时）。

    py-spy dump 抓到的现场::

        MainThread (idle): _shutdown (threading.py:1602)
        Thread-367 (idle): _connection_worker_thread (aiosqlite/core.py:59)

    单个测试文件跑不会触发：那种情况下模块级 engine 从未被真正用到，也就
    没有连接、没有线程。
    """
    yield
    import asyncio

    from thor.core import db as db_mod

    async def _close() -> None:
        engines = [db_mod.engine]
        for factory in db_mod._factories.values():
            bind = getattr(factory, "kw", {}).get("bind")
            if bind is not None and bind not in engines:
                engines.append(bind)
        for eng in engines:
            try:
                await eng.dispose()
            except Exception:      # noqa: BLE001 —— 收尾清理不该反过来让测试红
                pass

    asyncio.run(_close())


@pytest.fixture
async def redis():
    if fakeredis is None:
        pytest.skip("fakeredis not installed")
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    yield r
    await r.aclose()


@pytest.fixture
async def db_engines(tmp_path):
    """One physical SQLite database per logical service owner.

    A shared file is not a valid microservice surrogate: an Order transaction
    that calls Catalog while holding a write lock deadlocks on SQLite even
    though the production databases are independent.  Keep a full schema in
    every tiny test database (fast and convenient), but route ORM writes by the
    authoritative TABLE_DB registry.
    """
    from thor.core.db_bindings import LOGICAL_DBS

    engines = {
        name: create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / f'{name}.db'}")
        for name in LOGICAL_DBS
    }
    for engine in engines.values():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(CommerceBase.metadata.create_all)
    yield engines
    for engine in engines.values():
        await engine.dispose()


@pytest.fixture
async def db_engine(db_engines):
    """Compatibility handle for platform/agent unit tests."""
    from thor.core.db_bindings import PLATFORM
    return db_engines[PLATFORM]


@pytest.fixture
async def db_session(db_engines):
    from thor.core.db_bindings import PLATFORM, TABLE_DB

    binds = {
        mapper.class_: db_engines[TABLE_DB.get(mapper.local_table.name,
                                                PLATFORM)]
        for mapper in Base.registry.mappers
    }
    # Direct test setup may seed/query either application's ORM, but the
    # physical SQLite bind must still follow that model owner's table map.
    binds.update({
        mapper.class_: db_engines[COMMERCE_TABLE_DB.get(
            mapper.local_table.name,
            TABLE_DB.get(mapper.local_table.name, PLATFORM))]
        for mapper in CommerceBase.registry.mappers
    })
    factory = async_sessionmaker(
        db_engines[PLATFORM], binds=binds, expire_on_commit=False)
    async with factory() as s:
        yield s


async def _ret(v):
    return v


@asynccontextmanager
async def _session_ctx(factory):
    async with factory() as s:
        yield s


@pytest.fixture
async def client(redis, db_engines, monkeypatch):
    from thor.platform import main
    from thor.core import redis_client, db
    from MAPstore.core import database as commerce_database
    from MAPstore.runtime import internal_service_auth as commerce_internal_auth
    from MAPstore.services import shop_common as shop_common_mod
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app
    from MAPstore.services.shop_support.main import app as support_app
    from MAPstore.services.shop_erp.main import app as erp_app
    from thor.main import app as agent_app
    from thor.data.analytics.data_api import data_api as analytics_data_api
    from thor.data.analytics.metrics.registry import registry as metric_registry
    from thor.core.config import settings

    # A request-level integration test runs in split-service mode.  Unit tests
    # that call an owner function directly retain their explicit local session
    # and are not accidentally converted into RPC tests.
    for service, url in {
        "PLATFORM_SERVICE_URL": "http://platform",
        "CATALOG_SERVICE_URL": "http://shop-catalog",
        "ORDER_SERVICE_URL": "http://shop-order",
        "SUPPORT_SERVICE_URL": "http://shop-support",
        "ERP_SERVICE_URL": "http://shop-erp",
        "AGENT_SERVICE_URL": "http://agent",
    }.items():
        monkeypatch.setattr(settings, service, url)

    from thor.core.db_bindings import PLATFORM, TABLE_DB

    factories = {
        name: async_sessionmaker(engine, expire_on_commit=False)
        for name, engine in db_engines.items()
    }
    binds = {
        mapper.class_: db_engines[TABLE_DB.get(mapper.local_table.name,
                                                PLATFORM)]
        for mapper in Base.registry.mappers
    }
    # Platform dependencies occasionally serve DTOs spanning platform-owned
    # models; the test-facing setup session may seed every owner through binds.
    factory = async_sessionmaker(
        db_engines[PLATFORM], binds=binds, expire_on_commit=False)

    monkeypatch.setattr(redis_client, "get_redis", lambda: _ret(redis))
    monkeypatch.setattr(redis_client, "redis_client", redis)
    monkeypatch.setattr(commerce_internal_auth, "get_replay_redis",
                        lambda: _ret(redis))

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    monkeypatch.setattr(db, "session_factory", _factory)
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(db, "session_maker", lambda name: factories[name])
    monkeypatch.setattr(commerce_database, "session_maker",
                        lambda name: factories[name])

    async def _get_db(request: Request):
        async with factory() as s:
            yield s

    monkeypatch.setattr(db, "get_db", _get_db)
    # Commerce service dependencies resolve their per-domain session factory
    # through MAPstore.core.database, patched above to these isolated owners.

    # Route service-to-service httpx calls to the independently assembled ASGI
    # applications.  This is a transport boundary, not router inclusion: each
    # request still goes through serialization, auth headers, middleware and
    # the owner service's dependency graph exactly like a network request.
    service_apps = {
        "platform": main.app,
        "shop-catalog": catalog_app,
        "shop-order": order_app,
        "shop-support": support_app,
        "shop-erp": erp_app,
        "agent": agent_app,
    }

    class _ServiceMeshTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self._transports = {
                host: ASGITransport(app=service_app)
                for host, service_app in service_apps.items()
            }

        async def handle_async_request(self, request):
            transport = self._transports.get(request.url.host)
            if transport is None:
                raise httpx.ConnectError(
                    f"test service mesh has no route for {request.url.host}",
                    request=request,
                )
            return await transport.handle_async_request(request)

        async def aclose(self):
            for transport in self._transports.values():
                await transport.aclose()

    real_async_client = httpx.AsyncClient
    mesh_transport = _ServiceMeshTransport()

    def _mesh_async_client(*args, **kwargs):
        # Explicit transports belong to the test that supplied them.  All
        # ordinary production clients use the service mesh and therefore fail
        # on unknown hosts instead of accidentally reaching the network.
        kwargs.setdefault("transport", mesh_transport)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _mesh_async_client)

    # The application Data API is a process singleton, while this fixture
    # deliberately gives every test an isolated SQLite database.  Its
    # DatabaseMetricRegistry must therefore be refreshed from this exact
    # database before any endpoint can resolve a metric.  Previously the
    # default registry opened a second ``sqlite:///:memory:`` engine in its
    # worker loop; that database had neither the schema nor the seeded core
    # definitions.  Refreshing while owning the fixture session leaves the
    # registry cache self-contained, so synchronous Data API calls never try
    # to move the fixture's AsyncEngine across event loops.
    from thor.data.analytics.data_api import DatabaseMetricRegistry

    async with factory() as s:
        await metric_registry.seed_core(s)
        await s.commit()
        test_registry = DatabaseMetricRegistry(session_factory=_factory)
        await test_registry.refresh(s)
    # Restore the process singleton after the fixture; otherwise a later
    # non-client test could inherit a registry whose SQLite engine is already
    # disposed.
    monkeypatch.setattr(analytics_data_api, "registry", test_registry)
    analytics_data_api.clear_cache()

    from thor.llm_runtime import budget as budget_mod
    monkeypatch.setattr(budget_mod, "redis_client", redis)
    # Cached values live in this fixture's isolated fake Redis; only the
    # process-local single-flight locks need resetting between databases.
    monkeypatch.setattr(shop_common_mod, "_shopid_locks", {})

    async with AsyncClient(transport=ASGITransport(app=main.app),
                           base_url="http://test") as c:
        yield c
    await mesh_transport.aclose()
