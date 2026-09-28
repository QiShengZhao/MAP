"""Commerce-owned async database sessions and tenant RLS context.

Only Commerce domain URLs are accepted here.  In particular, a missing domain
URL never falls back to the Thor ``DATABASE_URL``.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from MAPstore.core.db_bindings import CATALOG, ERP, ORDER, SUPPORT


log = logging.getLogger("commerce.database")

LOGICAL_DBS = frozenset({CATALOG, ORDER, SUPPORT, ERP})
_URL_SETTING = {
    CATALOG: "CATALOG_DATABASE_URL",
    ORDER: "ORDER_DATABASE_URL",
    SUPPORT: "SUPPORT_DATABASE_URL",
    ERP: "ERP_DATABASE_URL",
}
_factories: dict[tuple[str, str], async_sessionmaker[AsyncSession]] = {}
_engines: dict[tuple[str, str], AsyncEngine] = {}


def url_of(db_name: str) -> str:
    """Return the required owner URL for one Commerce database."""
    setting = _URL_SETTING.get(db_name)
    if setting is None:
        raise ValueError(f"unknown Commerce database: {db_name}")
    value = os.environ.get(setting, "").strip()
    if not value:
        raise RuntimeError(f"{setting} is required; refusing database fallback")
    return value


def _engine_kwargs(url: str) -> dict:
    if url.startswith("sqlite"):
        return {}
    return {
        "pool_size": 10,
        "max_overflow": 10,
        "pool_pre_ping": True,
        "pool_recycle": 300,
    }


def session_maker(db_name: str) -> async_sessionmaker[AsyncSession]:
    """Create or return the lazy-cached factory for an owned Commerce DB."""
    url = url_of(db_name)
    key = (db_name, url)
    maker = _factories.get(key)
    if maker is None:
        engine = create_async_engine(url, **_engine_kwargs(url))
        _engines[key] = engine
        maker = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False)
        _factories[key] = maker
    return maker


async def dispose_engines(db_name: str | None = None) -> None:
    """Dispose Commerce connection pools during owner service shutdown."""
    keys = [key for key in _engines if db_name is None or key[0] == db_name]
    for key in keys:
        engine = _engines[key]
        await engine.dispose()
        _engines.pop(key, None)
        _factories.pop(key, None)


def get_db_for(db_name: str):
    """FastAPI dependency that scopes each request to its Commerce DB."""
    if db_name not in LOGICAL_DBS:
        raise ValueError(f"unknown Commerce database: {db_name}")

    async def _get_db_bound(request: Request):
        async with session_maker(db_name)() as session:
            try:
                tenant_id = getattr(request.state, "tenant_id", "") or ""
                if tenant_id:
                    await set_tenant_context(session, tenant_id)
                elif getattr(request.state, "commerce_service_context", False):
                    await set_service_context(session)
                else:
                    await set_tenant_context(session, "")
                yield session
            finally:
                await reset_context(session)

    _get_db_bound.__name__ = f"get_db_{db_name}"
    return _get_db_bound


@asynccontextmanager
async def session_for(db_name: str):
    """Open an owner session for a Commerce background task."""
    async with session_maker(db_name)() as session:
        await set_service_context(session)
        try:
            yield session
        finally:
            await reset_context(session)


@asynccontextmanager
async def tenant_session_for(db_name: str, tenant_id: str):
    """Open an owner session bound to one trusted Commerce tenant."""
    if not tenant_id:
        raise ValueError("tenant_id is required for a tenant owner session")
    async with session_maker(db_name)() as session:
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
    if session.bind and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT set_config('app.is_service', 'true', false)"))


async def set_platform_mapping_write_context(
        session: AsyncSession, platform_tenant_id: str) -> None:
    """Use the narrowly granted Catalog mapping writer after platform auth."""
    if not platform_tenant_id:
        raise ValueError("platform_tenant_id is required")
    if session.bind and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SET LOCAL ROLE catalog_platform_mapping_runtime"))
    await set_tenant_context(session, platform_tenant_id)


async def reset_context(session: AsyncSession) -> None:
    if session.bind and session.bind.dialect.name == "postgresql":
        try:
            await session.execute(text("RESET app.tenant_id"))
            await session.execute(text("RESET app.is_service"))
            await session.execute(text("RESET ROLE"))
        except Exception:
            log.warning("failed to reset Commerce database session context")


async def check_database_readiness(db_name: str) -> dict[str, bool]:
    """Probe the selected Commerce database without consulting Thor settings."""
    try:
        async with session_maker(db_name)() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:
        log.warning("Commerce database readiness failed for %s", db_name)
        raise HTTPException(503, "dependencies unavailable") from exc
    return {"ok": True}
