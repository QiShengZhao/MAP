"""Dedicated Commerce identity database session factory."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (AsyncEngine, AsyncSession, async_sessionmaker,
                                    create_async_engine)

from MAPstore.core.config import CommerceSettings, settings


def create_identity_engine(
        config: CommerceSettings | None = None) -> AsyncEngine:
    config = config or settings
    url = config.COMMERCE_IDENTITY_DATABASE_URL.strip()
    if not url:
        raise RuntimeError("COMMERCE_IDENTITY_DATABASE_URL is required")
    if not url.startswith(("postgresql+asyncpg://", "sqlite+aiosqlite://")):
        raise RuntimeError("Commerce identity database URL uses an unsupported driver")
    return create_async_engine(url, pool_pre_ping=True)


def create_identity_session_factory(engine: AsyncEngine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def require_identity_audit_runtime_privileges(db: AsyncSession) -> None:
    """Read-only production gate; bootstrap/migrator, never runtime, owns DDL."""
    if db.get_bind().dialect.name != "postgresql":
        raise RuntimeError("Commerce identity audit runtime privileges unavailable")
    ready = await db.scalar(text(
        "SELECT has_schema_privilege(runtime.oid, audit.relnamespace, 'USAGE') "
        "AND has_table_privilege(runtime.oid, audit.oid, 'SELECT') "
        "AND has_table_privilege(runtime.oid, audit.oid, 'INSERT') "
        "AND NOT has_table_privilege(runtime.oid, audit.oid, 'UPDATE') "
        "AND NOT has_table_privilege(runtime.oid, audit.oid, 'DELETE') "
        "AND NOT has_table_privilege(runtime.oid, audit.oid, 'TRUNCATE') "
        "AND NOT has_table_privilege(runtime.oid, audit.oid, 'REFERENCES') "
        "AND NOT has_table_privilege(runtime.oid, audit.oid, 'TRIGGER') "
        "AND NOT pg_has_role(runtime.oid, audit.relowner, 'MEMBER') "
        "FROM pg_catalog.pg_roles AS runtime "
        "JOIN pg_catalog.pg_class AS audit "
        "ON audit.oid = pg_catalog.to_regclass('public.identity_admin_audit') "
        "WHERE runtime.rolname = 'commerce_identity_runtime' "
        "AND current_user::text = runtime.rolname::text "
        "AND session_user::text = runtime.rolname::text "
        "AND NOT runtime.rolsuper AND NOT runtime.rolbypassrls AND NOT runtime.rolcreaterole"
    ))
    if ready is not True:
        raise RuntimeError("Commerce identity audit runtime privileges unavailable")
