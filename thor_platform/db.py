import logging
from contextlib import asynccontextmanager
from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from thor_platform.config import settings
from thor_platform.db_bindings import (
    AGENT_CONTROL, CATALOG, ERP, LOGICAL_DBS, ORDER, PLATFORM, SUPPORT)


def _engine_kwargs(url: str) -> dict:
    if url.startswith("sqlite"):
        return {}
    # Neon 无服务器库：空闲实例会休眠，长命连接随之失效。
    # pool_recycle 定期回收，避免 pool_pre_ping 在冷启动时对一批死连接
    # 逐个重连导致 Authentication timed out；池也相应收小。
    return dict(
        pool_size=10, max_overflow=10, pool_pre_ping=True,
        pool_recycle=300)


def _new_maker(url: str) -> async_sessionmaker:
    return async_sessionmaker(
        create_async_engine(url, **_engine_kwargs(url)),
        class_=AsyncSession, expire_on_commit=False)


class _LazySessionMaker:
    """Defer platform engine construction until the first actual DB use.

    Shop microservices import this module for domain bindings but must not
    construct or probe the platform database as a side effect of import.
    """
    def __init__(self, url_getter):
        self._url_getter = url_getter
        self._maker = None
        self._engine = None

    def _get(self):
        if self._maker is None:
            self._maker = _new_maker(self._url_getter())
            self._engine = self._maker.kw["bind"]
        return self._maker

    def __call__(self, *args, **kwargs):
        return self._get()(*args, **kwargs)


SessionLocal = _LazySessionMaker(lambda: settings.DATABASE_URL)


class _LazyEngine:
    """Compatibility handle for tests/maintenance code that disposes ``engine``."""
    async def dispose(self):
        maker = SessionLocal
        if isinstance(maker, _LazySessionMaker) and maker._maker is not None:
            await maker._engine.dispose()


engine = _LazyEngine()


# ---------- 垂直分库：按逻辑库取会话 ----------
_URL_SETTING = {AGENT_CONTROL: "AGENT_CONTROL_DATABASE_URL",
                CATALOG: "CATALOG_DATABASE_URL", ORDER: "ORDER_DATABASE_URL",
                SUPPORT: "SUPPORT_DATABASE_URL", ERP: "ERP_DATABASE_URL"}
_factories: dict[str, async_sessionmaker] = {}


def url_of(db_name: str) -> str:
    """Return a domain URL, with shared fallback only when explicitly enabled.

    ``DB_ALLOW_SHARED_FALLBACK`` exists for local sqlite/test and staged rollout.
    Production processes intentionally receive only their own DB credential;
    any attempt to reach an unconfigured foreign domain fails here.
    """
    if db_name == PLATFORM or db_name not in _URL_SETTING:
        return settings.DATABASE_URL
    value = getattr(settings, _URL_SETTING[db_name], "")
    if value:
        return value
    if settings.DB_ALLOW_SHARED_FALLBACK:
        return settings.DATABASE_URL
    raise RuntimeError(f"{_URL_SETTING[db_name]} is required; refusing platform DB fallback")


def session_maker(db_name: str) -> async_sessionmaker:
    """按逻辑库取 sessionmaker。

    与平台库同串时直接返回 `SessionLocal`（而不是另建一套）：单库部署下不会
    开出 4 倍连接池，测试替换 `SessionLocal` 也能自然覆盖到全部服务。
    """
    url = url_of(db_name)
    if url == settings.DATABASE_URL:
        return SessionLocal
    if db_name not in _factories:
        eng = create_async_engine(url, **_engine_kwargs(url))
        _factories[db_name] = async_sessionmaker(
            eng, class_=AsyncSession, expire_on_commit=False)
    return _factories[db_name]


def get_db_for(db_name: str):
    """生成某个逻辑库的 FastAPI 依赖。

    每个服务在模块加载时调一次，拿到稳定的可调用对象供 `Depends` 绑定；
    会话工厂在**每次请求**时解析，配置改动与测试替换都能即时生效。
    """
    if db_name not in LOGICAL_DBS:
        raise ValueError(f"unknown logical db: {db_name}")

    async def _get_db_bound(request: Request):
        async with session_maker(db_name)() as session:
            try:
                # Auth is validated against the platform DB, but shop routes
                # use another physical connection. Propagate the request
                # tenant to this domain session before any ORM query.
                tenant_id = getattr(request.state, "tenant_id", "")
                internal = (request.headers.get("X-Internal-Token", "")
                            == settings.INTERNAL_TOKEN)
                if tenant_id:
                    await set_tenant_context(session, tenant_id)
                elif internal:
                    await set_service_context(session)
                else:
                    # Public storefront starts without a tenant. Its shop
                    # resolver must bind one before reading business rows;
                    # empty context prevents accidental cross-tenant reads.
                    await set_tenant_context(session, "")
                yield session
            finally:
                await reset_context(session)

    _get_db_bound.__name__ = f"get_db_{db_name}"
    return _get_db_bound


@asynccontextmanager
async def session_for(db_name: str):
    """后台任务用的逻辑库会话（对应 session_factory 的分库版）。"""
    async with session_maker(db_name)() as session:
        await set_service_context(session)
        try:
            yield session
        finally:
            await reset_context(session)


@asynccontextmanager
async def tenant_session_for(db_name: str, tenant_id: str):
    """Open an owner session bound to one trusted tenant claim."""
    if not tenant_id:
        raise ValueError("tenant_id is required for a tenant owner session")
    async with session_maker(db_name)() as session:
        await set_tenant_context(session, tenant_id)
        try:
            yield session
        finally:
            await reset_context(session)


@asynccontextmanager
async def session_factory():
    """审计写入等后台任务使用的 service 级会话。"""
    async with SessionLocal() as session:
        await set_service_context(session)
        try:
            yield session
        finally:
            await reset_context(session)


async def get_db():
    async with SessionLocal() as session:
        try:
            yield session
        finally:
            await reset_context(session)

@asynccontextmanager
async def tenant_session(tenant_id: str):
    """带 RLS 上下文的会话：DB 层兜底租户隔离"""
    async with SessionLocal() as session:
        await set_tenant_context(session, tenant_id)
        try:
            yield session
        finally:
            await reset_context(session)


async def set_tenant_context(session: AsyncSession, tenant_id: str) -> None:
    if session.bind and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, false)"),
            {"tid": tenant_id})


async def set_service_context(session: AsyncSession) -> None:
    """Grant RLS service context for a validated internal/worker operation."""
    if session.bind and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT set_config('app.is_service', 'true', false)"))


async def set_platform_mapping_write_context(session: AsyncSession,
                                             platform_tenant_id: str) -> None:
    """Enter the mapping-writer role only after platform authorization."""
    if session.bind and session.bind.dialect.name == "postgresql":
        await session.execute(text("SET LOCAL ROLE catalog_platform_mapping_runtime"))
    await set_tenant_context(session, platform_tenant_id)


async def reset_context(session: AsyncSession) -> None:
    if session.bind and session.bind.dialect.name == "postgresql":
        try:
            await session.execute(text("RESET app.tenant_id"))
            await session.execute(text("RESET app.is_service"))
            await session.execute(text("RESET ROLE"))
        except Exception:
            pass

RLS_SQL = """
DO $$
DECLARE t RECORD;
BEGIN
  FOR t IN
    -- Apply only to base tables: compatibility views such as agent_memory
    -- may also expose tenant_id, but ALTER TABLE ... ENABLE ROW LEVEL
    -- SECURITY on a view raises WrongObjectType and aborts the migration.
    SELECT c.table_name FROM information_schema.columns c
    JOIN information_schema.tables tb
      ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
    WHERE c.column_name = 'tenant_id' AND c.table_schema = 'public'
      AND tb.table_type = 'BASE TABLE'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t.table_name);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t.table_name);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t.table_name);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING '
      '(tenant_id = current_setting(''app.tenant_id'', true) '
      ' OR current_setting(''app.is_service'', true) = ''true'') '
      'WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true) '
      ' OR current_setting(''app.is_service'', true) = ''true'')', t.table_name);
  END LOOP;
END $$;
"""
