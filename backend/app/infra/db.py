from contextlib import asynccontextmanager
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from app.config import settings
from app.infra.db_bindings import CATALOG, LOGICAL_DBS, ORDER, PLATFORM, SUPPORT


def _engine_kwargs(url: str) -> dict:
    if url.startswith("sqlite"):
        return {}
    # Neon 无服务器库：空闲实例会休眠，长命连接随之失效。
    # pool_recycle 定期回收，避免 pool_pre_ping 在冷启动时对一批死连接
    # 逐个重连导致 Authentication timed out；池也相应收小。
    return dict(
        pool_size=10, max_overflow=10, pool_pre_ping=True,
        pool_recycle=300)


engine = create_async_engine(settings.DATABASE_URL,
                             **_engine_kwargs(settings.DATABASE_URL))
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# ---------- 垂直分库：按逻辑库取会话 ----------
_URL_SETTING = {CATALOG: "CATALOG_DATABASE_URL", ORDER: "ORDER_DATABASE_URL",
                SUPPORT: "SUPPORT_DATABASE_URL"}
_factories: dict[str, async_sessionmaker] = {}


def url_of(db_name: str) -> str:
    """逻辑库的连接串；未单独配置即回落到平台库。"""
    if db_name == PLATFORM or db_name not in _URL_SETTING:
        return settings.DATABASE_URL
    return getattr(settings, _URL_SETTING[db_name], "") or settings.DATABASE_URL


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

    async def _get_db_bound():
        async with session_maker(db_name)() as session:
            try:
                yield session
            finally:
                await reset_context(session)

    _get_db_bound.__name__ = f"get_db_{db_name}"
    return _get_db_bound


@asynccontextmanager
async def session_for(db_name: str):
    """后台任务用的逻辑库会话（对应 session_factory 的分库版）。"""
    async with session_maker(db_name)() as session:
        if session.bind and session.bind.dialect.name == "postgresql":
            await session.execute(
                text("SELECT set_config('app.is_service', 'true', false)"))
        try:
            yield session
        finally:
            await reset_context(session)


@asynccontextmanager
async def session_factory():
    """审计写入等后台任务使用的 service 级会话。"""
    async with SessionLocal() as session:
        if session.bind and session.bind.dialect.name == "postgresql":
            await session.execute(
                text("SELECT set_config('app.is_service', 'true', false)"))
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


async def reset_context(session: AsyncSession) -> None:
    if session.bind and session.bind.dialect.name == "postgresql":
        try:
            await session.execute(text("RESET app.tenant_id"))
            await session.execute(text("RESET app.is_service"))
        except Exception:
            pass

RLS_SQL = """
DO $$
DECLARE t RECORD;
BEGIN
  FOR t IN
    -- 只对基表生效：agent_memory 这类兼容视图同样带 tenant_id 列，
    -- 对视图执行 ALTER TABLE ... ENABLE ROW LEVEL SECURITY 会直接报
    -- WrongObjectType，整条迁移链就断在这里。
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
