import os

os.environ.update(
    ENV="test", EVENT_BUS="redis", SANDBOX_BACKEND="local",
    JWT_SECRET="test-secret-key-at-least-32-bytes-long!!",
    JWT_ACTIVE_KID="test",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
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

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.domain.models import Base
# Agent 版本表不在共享 ``app.domain`` 初始化时自动加载，以免
# MAPstore 微服务反向激活 Agent 副作用。测试套件同时覆盖平台与
# Agent，必须在 create_all 之前显式登记这些表，否则测试顺序会导致
# 监听器已激活但 workflow_versions 尚未建表。
from app.domain import version_models as _version_models  # noqa: E402,F401


@pytest.fixture(scope="session", autouse=True)
def _dispose_app_engines():
    """会话结束时关掉 app 模块级 engine，否则整个 pytest 进程退不出去。

    ``app/infra/db.py`` 在 **import 时**就建了 ``engine``（测试环境指向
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

    from app.infra import db as db_mod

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
async def db_engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as s:
        yield s


async def _ret(v):
    return v


@asynccontextmanager
async def _session_ctx(factory):
    async with factory() as s:
        yield s


@pytest.fixture
async def client(redis, db_engine, monkeypatch):
    from app import main
    from app.infra import redis_client, db
    from MAPstore.services import shop_common as shop_common_mod
    from app.analytics.data_api import data_api as analytics_data_api
    from app.analytics.metrics.registry import registry as metric_registry

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    monkeypatch.setattr(redis_client, "get_redis", lambda: _ret(redis))
    monkeypatch.setattr(redis_client, "redis_client", redis)

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    monkeypatch.setattr(db, "session_factory", _factory)
    monkeypatch.setattr(db, "SessionLocal", factory)

    async def _get_db():
        async with factory() as s:
            yield s

    monkeypatch.setattr(db, "get_db", _get_db)

    # The application Data API is a process singleton, while this fixture
    # deliberately gives every test an isolated SQLite database.  Its
    # DatabaseMetricRegistry must therefore be refreshed from this exact
    # database before any endpoint can resolve a metric.  Previously the
    # default registry opened a second ``sqlite:///:memory:`` engine in its
    # worker loop; that database had neither the schema nor the seeded core
    # definitions.  Refreshing while owning the fixture session leaves the
    # registry cache self-contained, so synchronous Data API calls never try
    # to move the fixture's AsyncEngine across event loops.
    from app.analytics.data_api import DatabaseMetricRegistry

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

    from app.runtime import budget as budget_mod
    monkeypatch.setattr(budget_mod, "redis_client", redis)
    # shop_id / platform_tenant_id 进程内缓存按测试隔离（每个测试独立库）
    monkeypatch.setattr(shop_common_mod, "_shopid_cache", {})

    async with AsyncClient(transport=ASGITransport(app=main.app),
                           base_url="http://test") as c:
        yield c
