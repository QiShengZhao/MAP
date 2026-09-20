"""单库 → 垂直多库的迁移工具（platform / catalog / order / support / erp）。

策略：每个物理库只执行归属表的 schema bootstrap，绝不把其他域的空表复制过去。
跨库外键在物理边界上不创建（由 service/RPC 约束），同域表仍保留列与索引。

连接串取自环境（与运行时同名）：
  DATABASE_URL           源库，同时继续作为 platform 库
  CATALOG_DATABASE_URL / ORDER_DATABASE_URL / SUPPORT_DATABASE_URL / ERP_DATABASE_URL
未配置的目标库自动跳过；运行时是否允许共享库回落由
`DB_ALLOW_SHARED_FALLBACK` 显式控制，生产环境不允许。

上线切换顺序（每切一个库都可以单独做）：
  1. 停写（或停整站）：docker compose stop api shop-catalog shop-order shop-support
  2. python scripts/split_databases.py migrate     # 目标库建全量表结构
  3. python scripts/split_databases.py copy        # 拷贝归属表数据
  4. python scripts/split_databases.py verify      # 行数一致才继续
  5. python scripts/split_databases.py schema-verify  # 目标库表集合必须精确匹配
  6. python scripts/split_databases.py schema-prune    # 只删除空的外域残留表
  7. 配置 *_DATABASE_URL 后重启服务
  8. 观察无误后，用 `prune-sql` 输出的 SQL 手动清理源库中已搬走的表数据
     （工具只打印语句，不代为执行）

回滚：清掉 *_DATABASE_URL 重启即回单库；源库数据在第 6 步之前从未被动过。
"""
import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND.parent))

from sqlalchemy import (CheckConstraint, bindparam, inspect, select,
                        text)  # noqa: E402
from sqlalchemy.schema import AddConstraint, CreateIndex, CreateTable  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.infra.db_base import Base  # noqa: E402
from app.infra.owned_schema import (apply_owner_scoped_rls,
                                    owner_scoped_rls_issues)  # noqa: E402
from app.domain import (annotation_models, d5_roles, eval_models, guard_models,
                        lineage_models, preference_models, reward_models,
                        rsi_models, version_models)  # noqa: F401,E402
from app.infra.db_bindings import (LOGICAL_DBS, PLATFORM, TABLE_DB,  # noqa: E402
                                   tables_of)
from app.infra.db_bindings import CATALOG, ERP  # noqa: E402

# Import domain modules so Base.metadata contains every registered shop table.
from MAPstore.backend.domain import (catalog_models, content_product_models, commerce_order_models,
                                     support_models, erp_models, c4_product_model,
                                     c5_storefront_models, c6_ugc_models,
                                     d3_inventory_integrity, d4_openapi_models,
                                     d6_data_transfer, e1_notifications,
                                     e2_customers, e3_b2b, e4_apac,
                                     fulfillment_saga_models,
                                     marketing_models,
                                     order_event_models,
                                     order_models)  # noqa: F401,E402
from agent.domain import models as agent_models  # noqa: F401,E402

BATCH = 1000


def _url(db_name: str) -> str | None:
    if db_name == PLATFORM:
        return os.environ.get("DATABASE_URL", "")
    return os.environ.get(f"{db_name.upper()}_DATABASE_URL", "") or None


def _admin_url(db_name: str) -> str | None:
    """Migration owner URL; runtime URL remains the copy/verify target."""
    return (os.environ.get(f"{db_name.upper()}_DATABASE_ADMIN_URL", "")
            or _url(db_name))


def _targets() -> dict[str, str]:
    """已配置且不同于源库的目标：{逻辑库: url}。"""
    src = _url(PLATFORM)
    out = {}
    for db in LOGICAL_DBS:
        if db == PLATFORM:
            continue
        u = _url(db)
        if u and u != src:
            out[db] = u
    return out


def cmd_plan() -> int:
    print("表归属（app/infra/db_bindings.py）：")
    for db in LOGICAL_DBS:
        tables = tables_of(db)
        mark = "（源库，不动）" if db == PLATFORM else (
            "" if _targets().get(db) else "（未配置目标，留在共享库）")
        print(f"\n[{db}] {len(tables)} 表 {mark}")
        for t in tables:
            print(f"  - {t}")
    unregistered = [t.name for t in Base.metadata.sorted_tables
                    if t.name not in TABLE_DB]
    if unregistered:
        print(f"\n!! 未登记归属的表（默认按 platform 处理）：{unregistered}")
    return 0


def cmd_migrate() -> int:
    """对每个已配置的目标库执行归属表 bootstrap（不跑全量 Alembic）。"""
    targets = _targets()
    if not targets:
        print("没有配置任何 *_DATABASE_URL，无事可做")
        return 0
    for db, url in targets.items():
        print(f"== owned-schema bootstrap @ {db} ({len(tables_of(db))} tables) ==")
        try:
            asyncio.run(_bootstrap(_admin_url(db), db))
        except Exception as exc:  # noqa: BLE001
            print(f"!! {db} bootstrap 失败: {exc}", file=sys.stderr)
            return 1
    return 0


async def _bootstrap(url: str, db_name: str) -> None:
    """Create only tables owned by ``db_name``.

    Foreign keys crossing a physical database are intentionally omitted; those
    references are service-level contracts and cannot be PostgreSQL FKs anyway.
    Same-domain FKs, indexes, and additive columns are applied on every run.
    """
    missing = [name for name in tables_of(db_name)
               if name not in Base.metadata.tables]
    if missing:
        raise RuntimeError(
            f"{db_name} tables missing from model metadata: {sorted(missing)}")
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await _set_service_context(conn)
            # SQLAlchemy's topological ordering is required here: alphabetical
            # order attempts product_variants before products on PostgreSQL.
            # Filter only after sorting so same-domain FK prerequisites exist;
            # cross-domain FKs are excluded below at the physical boundary.
            owned = set(tables_of(db_name))
            ordered = [table for table in Base.metadata.sorted_tables
                       if table.name in owned]
            for table in ordered:
                name = table.name
                existing = await conn.run_sync(lambda c: inspect(c).get_table_names())
                same_domain_fks = [fk for fk in table.foreign_key_constraints
                                   if TABLE_DB.get(fk.referred_table.name) == db_name]
                await conn.execute(CreateTable(
                    table, if_not_exists=True,
                    include_foreign_key_constraints=same_domain_fks))
                if name in existing:
                    columns = await conn.run_sync(
                        lambda c: {x["name"] for x in inspect(c).get_columns(name)})
                    for column in table.columns:
                        if column.name not in columns:
                            await _add_missing_column(conn, table, column)
                known_indexes = await conn.run_sync(
                    lambda c: {i["name"] for i in inspect(c).get_indexes(name)})
                for index in table.indexes:
                    if index.name and index.name not in known_indexes:
                        await conn.execute(CreateIndex(index, if_not_exists=True))
                # ``CREATE TABLE IF NOT EXISTS`` cannot evolve constraints on
                # an already-owned vertical database.  Add named CHECKs
                # explicitly so model/Alembic safety invariants (for example
                # non-negative shipping SLA values and min <= max) are also
                # present in the real Order database.  Other constraint kinds
                # remain explicit migrations because adding a UNIQUE/FK can
                # require a data-cleanup decision.
                if conn.dialect.name != "sqlite":
                    known_checks = await conn.run_sync(lambda c: {
                        item.get("name") for item in
                        inspect(c).get_check_constraints(name)
                    })
                    for constraint in table.constraints:
                        if (isinstance(constraint, CheckConstraint)
                                and constraint.name
                                and constraint.name not in known_checks):
                            await conn.execute(AddConstraint(constraint))
                            known_checks.add(constraint.name)
            if db_name == CATALOG:
                from app.infra.catalog_search_schema import apply_upgrade
                await conn.run_sync(apply_upgrade)
                from app.infra.public_catalog import apply_upgrade as public_upgrade
                await conn.run_sync(public_upgrade)
            await _apply_rls(conn, db_name)
            await _grant_runtime(conn, db_name)
    finally:
        await engine.dispose()


def _column_default(column):
    """Resolve a model default once for an existing-row backfill.

    SQLAlchemy wraps callable defaults so they accept an optional execution
    context.  Calling with ``None`` matches its normal Python-side behavior
    for context-free defaults such as ``dict`` and ``now``.  Primary-key or
    unique backfills remain fail-closed at the database constraint boundary;
    the whole domain bootstrap runs in one transaction.
    """
    default = column.default
    if default is None:
        return None, False
    value = default.arg
    if callable(value):
        value = value(None)
    return value, True


async def _add_missing_column(conn, table, column) -> None:
    """Add one model column without breaking populated PostgreSQL tables.

    Adding ``NOT NULL`` directly is valid only for an empty table.  Production
    split databases already contain orders and ERP rows, so a new required
    column must be added nullable, backfilled from its model default, and only
    then constrained.  The caller's transaction makes all three statements
    atomic and rolls them back together on any constraint/default failure.
    """
    table_name = table.name
    column_name = column.name
    ddl = column.type.compile(dialect=conn.dialect)
    await conn.execute(text(
        f'ALTER TABLE "{table_name}" ADD COLUMN IF NOT EXISTS '
        f'"{column_name}" {ddl}'))
    if column.nullable:
        return

    value, has_default = _column_default(column)
    if has_default:
        # Use the mapped Column rather than an untyped text() bind.  asyncpg
        # otherwise infers JSON/JSONB defaults such as ``{}`` as strings and
        # rejects the Python dict before PostgreSQL can cast it.
        await conn.execute(
            table.update()
            .where(column.is_(None))
            .values({column_name: value}))
    else:
        null_rows = int(await conn.scalar(text(
            f'SELECT COUNT(*) FROM "{table_name}" '
            f'WHERE "{column_name}" IS NULL')) or 0)
        if null_rows:
            raise RuntimeError(
                f'{table_name}.{column_name} is required but has no model '
                f'default for {null_rows} existing rows')

    if conn.dialect.name == "postgresql":
        await conn.execute(text(
            f'ALTER TABLE "{table_name}" ALTER COLUMN '
            f'"{column_name}" SET NOT NULL'))


async def _count(conn, table: str) -> int:
    await _set_service_context(conn)
    return await conn.scalar(text(f'SELECT COUNT(*) FROM "{table}"')) or 0


async def _set_service_context(conn) -> None:
    """Make RLS-protected migration reads/writes visible to the service role.

    Raw migration connections do not pass through ``infra.db.session_for``
    (which normally sets this context).  A plain COUNT/copy would otherwise
    see zero rows under FORCE RLS and report false-success parity.  ``SET
    LOCAL`` is transaction-scoped and SQLite is intentionally skipped.
    """
    if getattr(getattr(conn, "dialect", None), "name", None) == "postgresql":
        await conn.execute(text("SET LOCAL app.is_service = 'true'"))


def _tenant_owned_tables(db_name: str) -> tuple[str, ...]:
    """Return only this owner's metadata tables that carry ``tenant_id``.

    ``RLS_SQL`` is intentionally global for platform migrations.  A vertical
    database can retain legacy foreign tables during a phased cutover, so a
    split bootstrap must never use that discover-all helper: it would rewrite
    policies outside the requested owner.  The registry and loaded metadata
    are both required here; a missing model is a release error rather than an
    excuse to widen DDL scope.
    """
    missing = [name for name in tables_of(db_name)
               if name not in Base.metadata.tables]
    if missing:
        raise RuntimeError(
            f"{db_name} tables missing from model metadata: {sorted(missing)}")
    return tuple(name for name in tables_of(db_name)
                 if "tenant_id" in Base.metadata.tables[name].c)


async def _apply_rls(conn, db_name: str) -> None:
    """Apply tenant RLS to exactly the requested logical owner's tables."""
    mapping_table = "platform_category_mappings"
    generic_tables = tuple(name for name in _tenant_owned_tables(db_name)
                           if name != mapping_table)
    await apply_owner_scoped_rls(conn, generic_tables)
    if db_name == CATALOG and mapping_table in tables_of(db_name):
        from app.infra.platform_category_mapping_security import (
            apply_platform_category_mapping_security,
            harden_platform_category_mapping_grants,
        )
        await conn.run_sync(apply_platform_category_mapping_security)
        await conn.run_sync(harden_platform_category_mapping_grants)


_RUNTIME_ROLE = {
    "catalog": "catalog_runtime",
    "order": "order_runtime",
    "support": "support_runtime",
    "erp": "erp_runtime",
}


async def _grant_runtime(conn, db_name: str) -> None:
    """Grant the runtime role access to this owner's objects only.

    A vertical database can contain legacy foreign tables during a controlled
    transition.  ``GRANT ... ON ALL TABLES IN SCHEMA public`` would hand the
    commerce runtime access to those tables just because a bootstrap ran.  New
    grants are therefore enumerated from the same owner registry used for
    DDL; no schema-wide default privilege is installed here.
    """
    if conn.dialect.name != "postgresql":
        return
    role = _RUNTIME_ROLE[db_name]
    await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
    for name in tables_of(db_name):
        if db_name == CATALOG and name == "platform_category_mappings":
            await conn.execute(text(f'GRANT SELECT ON TABLE "{name}" TO "{role}"'))
            continue
        await conn.execute(text(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{name}" '
            f'TO "{role}"'))

    # SQLAlchemy UUID/string primary keys need no sequence grant today, but
    # support a future serial/identity owner column without broadening access
    # to every sequence in ``public``.
    sequence_names = text("""
        SELECT seq.relname
        FROM pg_class seq
        JOIN pg_namespace ns ON ns.oid = seq.relnamespace
        JOIN pg_depend dep ON dep.objid = seq.oid
        JOIN pg_class owner_table ON owner_table.oid = dep.refobjid
        JOIN pg_namespace owner_ns ON owner_ns.oid = owner_table.relnamespace
        WHERE seq.relkind = 'S'
          AND ns.nspname = 'public'
          AND owner_ns.nspname = 'public'
          AND owner_table.relname IN :table_names
          AND dep.deptype IN ('a', 'i')
    """).bindparams(bindparam("table_names", expanding=True))
    result = await conn.execute(sequence_names, {
        "table_names": list(tables_of(db_name)),
    })
    for (name,) in result:
        await conn.execute(text(
            f'GRANT USAGE, SELECT, UPDATE ON SEQUENCE "{name}" '
            f'TO "{role}"'))


async def _has_table(conn, table: str) -> bool:
    return await conn.run_sync(lambda c: inspect(c).has_table(table))


async def _primary_key_set(conn, table) -> set[tuple] | None:
    """Read a table's primary-key set with SQLAlchemy type/result handling."""
    columns = list(table.primary_key.columns)
    if not columns:
        return None
    await _set_service_context(conn)
    statement = table.select().with_only_columns(*columns).order_by(*columns)
    result = await conn.stream(statement)
    values: set[tuple] = set()
    async for chunk in result.mappings().partitions(BATCH):
        for row in chunk:
            values.add(tuple(row[column.name] for column in columns))
    return values


async def _copy_table(src, dst, table) -> int:
    # Typed SELECT is as important as typed INSERT: SQLite returns DateTime
    # and JSON values in driver-native forms only when SQLAlchemy result
    # processors are attached to the statement.
    select_stmt = select(*table.columns)
    if table.primary_key.columns:
        select_stmt = select_stmt.order_by(*table.primary_key.columns)
    # Keep SQLAlchemy's column types on the INSERT.  A raw text statement
    # bypasses JSON/ARRAY bind processors and asyncpg rejects Python lists or
    # dicts (notably ops_automation_runs.actions).
    insert = table.insert()
    copied = 0
    async with src.begin() as sc, dst.begin() as dc:
        await _set_service_context(sc)
        await _set_service_context(dc)
        result = await sc.stream(select_stmt)
        async for chunk in result.mappings().partitions(BATCH):
            rows = [dict(r) for r in chunk]
            await dc.execute(insert, rows)
            copied += len(rows)
    return copied


def _copy_order(db_name: str) -> list[str]:
    """Return owned tables in FK-safe metadata order."""
    owned = set(tables_of(db_name))
    ordered = [table.name for table in Base.metadata.sorted_tables
               if table.name in owned]
    missing = owned - set(ordered)
    if missing:
        raise RuntimeError(
            f"{db_name} tables missing from model metadata: {sorted(missing)}")
    assert set(ordered) == owned
    return ordered


async def _copy(force: bool) -> int:
    targets = _targets()
    if not targets:
        print("没有配置任何 *_DATABASE_URL，无事可做")
        return 0
    src_engine = create_async_engine(_url(PLATFORM))
    code = 0
    try:
        for db, url in targets.items():
            dst_engine = create_async_engine(url)
            try:
                print(f"== 拷贝 {db} ← 源库 ==")
                # Copy in SQLAlchemy's FK topological order.  The binding
                # registry is intentionally grouped by domain, not by FK
                # dependency (e.g. ORDER's orders must precede order_items).
                for name in _copy_order(db):
                    table = Base.metadata.tables[name]
                    async with dst_engine.connect() as dc:
                        existing = await _count(dc, name)
                    # A freshly introduced ORDER-owned table may not exist in
                    # the legacy shared source yet.  Treat it as an empty
                    # source, but never silently accept a non-empty target.
                    async with src_engine.connect() as sc:
                        source_exists = await _has_table(sc, name)
                    if not source_exists:
                        if existing:
                            print(f"  !! {name}: 源表不存在但目标有 {existing} 行")
                            code = 1
                        else:
                            print(f"  {name}: 源表不存在，目标保持 0 行")
                        continue
                    if existing and not force:
                        async with src_engine.connect() as sc, \
                                dst_engine.connect() as dc:
                            source_count = await _count(sc, name)
                            source_keys = await _primary_key_set(sc, table)
                            target_keys = await _primary_key_set(dc, table)
                        if (source_count == existing and source_keys is not None
                                and target_keys is not None
                                and source_keys == target_keys):
                            print(f"  {name}: 已完成 ({existing} 行)，安全跳过")
                            continue
                        reason = ("无主键，无法安全续传"
                                  if source_keys is None or target_keys is None
                                  else f"主键集合不一致（源缺 {list(source_keys - target_keys)[:5]}，"
                                       f"目标多 {list(target_keys - source_keys)[:5]}）")
                        print(f"  !! {name} 目标已有 {existing} 行，源 {source_count} 行；"
                              f"拒绝覆盖：{reason}（--force 前需自行清空）")
                        code = 1
                        continue
                    n = await _copy_table(src_engine, dst_engine, table)
                    print(f"  {name}: {n} 行")
            finally:
                await dst_engine.dispose()
    finally:
        await src_engine.dispose()
    return code


async def _verify() -> int:
    targets = _targets()
    if not targets:
        print("没有配置任何 *_DATABASE_URL，无事可做")
        return 0
    src_engine = create_async_engine(_url(PLATFORM))
    code = 0
    try:
        for db, url in targets.items():
            dst_engine = create_async_engine(url)
            try:
                print(f"== 校验 {db} ==")
                for name in tables_of(db):
                    async with src_engine.connect() as sc, \
                            dst_engine.connect() as dc:
                        source_exists = await _has_table(sc, name)
                        s = await _count(sc, name) if source_exists else 0
                        d = await _count(dc, name)
                        src_keys = (await _primary_key_set(sc, Base.metadata.tables[name])
                                    if source_exists else set())
                        dst_keys = await _primary_key_set(dc, Base.metadata.tables[name])
                    ok = "OK " if s == d else "!!MISMATCH"
                    pk_ok = src_keys == dst_keys
                    if s != d or (src_keys is not None and not pk_ok):
                        code = 1
                    if src_keys is None:
                        pk_note = "pk=unavailable"
                    elif pk_ok:
                        pk_note = "pk=OK"
                    else:
                        missing = list(src_keys - dst_keys)[:5]
                        extra = list(dst_keys - src_keys)[:5]
                        pk_note = f"pk=MISMATCH missing={missing} extra={extra}"
                    print(f"  [{ok}] {name}: 源 {s} / 目标 {d} {pk_note}")
            finally:
                await dst_engine.dispose()
    finally:
        await src_engine.dispose()
    return code


async def _schema_state(conn, db_name: str) -> tuple[set[str], set[str], dict[str, int]]:
    """Return ``(missing, extra, extra_row_counts)`` for one target schema.

    ``_bootstrap`` is intentionally additive for safe rolling upgrades.  That
    means a target can contain empty tables left over from the old monolith.
    Schema cutover needs a separate, explicit reconciliation step so an old
    table cannot remain available by accident.
    """
    actual = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    expected = set(tables_of(db_name))
    missing = expected - actual
    extra = actual - expected
    counts: dict[str, int] = {}
    for name in sorted(extra):
        counts[name] = await _count(conn, name)
    return missing, extra, counts


async def _schema_verify(url: str, db_name: str) -> tuple[set[str], set[str], dict[str, int]]:
    """Inspect one physical DB without changing it."""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await _schema_state(conn, db_name)
    finally:
        await engine.dispose()


async def _rls_issues(url: str, db_name: str) -> list[str]:
    """List tenant-bearing PostgreSQL tables without enforced isolation."""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await _rls_issues_conn(conn, db_name)
    finally:
        await engine.dispose()


async def _rls_issues_conn(conn, db_name: str) -> list[str]:
    """Inspect only tenant tables owned by ``db_name``.

    Do not use an unrestricted information-schema scan here.  Verification
    must not classify an unrelated legacy Agent/platform table as a commerce
    release mutation target, and the release path must leave that policy
    untouched.
    """
    mapping_table = "platform_category_mappings"
    generic_tables = tuple(name for name in _tenant_owned_tables(db_name)
                           if name != mapping_table)
    issues = await owner_scoped_rls_issues(conn, generic_tables)
    if db_name == CATALOG and mapping_table in tables_of(db_name):
        from app.infra.platform_category_mapping_security import (
            platform_category_mapping_security_issues,
        )
        issues.extend(await conn.run_sync(platform_category_mapping_security_issues))
    return sorted(set(issues))


async def _search_issues(url: str, db_name: str) -> list[str]:
    if db_name != CATALOG:
        return []
    from app.infra.catalog_search_schema import search_schema_issues
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            from app.infra.public_catalog import schema_issues as public_issues
            return (await conn.run_sync(search_schema_issues)
                    + await conn.run_sync(public_issues))
    finally:
        await engine.dispose()


async def _schema_prune(url: str, db_name: str) -> None:
    """Reconcile one target DB, dropping only empty non-owned tables.

    This is deliberately stricter than ``DROP ... CASCADE``: missing owned
    tables abort before any mutation, and every extra table must be empty.  A
    non-empty foreign-domain table is a migration/data-loss hazard and is
    rejected with its row count.  DDL runs in one transaction where supported;
    a failed drop therefore leaves the target unchanged.
    """
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            missing, extra, counts = await _schema_state(conn, db_name)
            if missing:
                raise RuntimeError(
                    f"{db_name} schema missing owned tables; refusing prune: "
                    f"{sorted(missing)}")
            nonempty = {name: count for name, count in counts.items() if count}
            if nonempty:
                raise RuntimeError(
                    f"{db_name} schema has non-empty foreign tables; refusing "
                    f"prune: {nonempty}")
            for name in sorted(extra):
                # Do not use CASCADE: an unexpected dependency must abort the
                # transaction instead of deleting another table implicitly.
                await conn.execute(text(f'DROP TABLE "{name}"'))
            missing_after, extra_after, counts_after = await _schema_state(
                conn, db_name)
            if missing_after or extra_after:
                raise RuntimeError(
                    f"{db_name} schema is not exact after prune: missing="
                    f"{sorted(missing_after)} extra={sorted(extra_after)} "
                    f"counts={counts_after}")
            # RLS is part of the physical schema contract, not an optional
            # post-cutover hardening step.
            issues = await _rls_issues_conn(conn, db_name)
            if issues:
                raise RuntimeError(
                    f"{db_name} tenant tables lack ENABLE+FORCE/policy: "
                    f"{sorted(issues)}")
    finally:
        await engine.dispose()


async def _schema_command(*, prune: bool) -> int:
    """Verify or safely reconcile all configured target schemas."""
    targets = _targets()
    if not targets:
        print("没有配置任何 *_DATABASE_URL，无事可做")
        return 0
    code = 0
    for db_name, url in targets.items():
        if prune:
            try:
                # Reconciliation can issue DROP TABLE and therefore must use
                # the explicitly scoped migration owner.  Runtime roles stay
                # DML-only and are intentionally unable to perform this DDL.
                await _schema_prune(_admin_url(db_name), db_name)
            except Exception as exc:  # noqa: BLE001
                print(f"!! {db_name} schema-prune 失败: {exc}", file=sys.stderr)
                code = 1
                continue
            print(f"[OK] {db_name} schema exact; empty foreign tables removed")
            continue
        missing, extra, counts = await _schema_verify(url, db_name)
        rls_issues = await _rls_issues(url, db_name)
        search_issues = await _search_issues(url, db_name)
        if missing or extra or rls_issues or search_issues:
            print(f"!! {db_name} schema mismatch: missing={sorted(missing)} "
                  f"extra={sorted(extra)} extra_rows={counts} "
                  f"rls_issues={sorted(rls_issues)} search_issues={search_issues}")
            code = 1
        else:
            print(f"[OK] {db_name} schema exact ({len(tables_of(db_name))} tables)")
    return code


def cmd_prune_sql() -> int:
    """打印把已搬走的表从源库清空的 SQL（只打印，不执行）。"""
    targets = _targets()
    if not targets:
        print("-- 没有已切换的目标库，无可清理")
        return 0
    print("-- 确认 verify 全部 OK、新库运行稳定后，再在源库手动执行：")
    for db in targets:
        print(f"\n-- {db} 域（数据已在 {_targets()[db].split('@')[-1]}）")
        for name in tables_of(db):
            print(f'TRUNCATE TABLE "{name}" CASCADE;')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=[
        "plan", "migrate", "bootstrap", "copy", "verify",
        "schema-verify", "schema-prune", "prune-sql",
    ])
    ap.add_argument("--force", action="store_true",
                    help="copy：目标表非空时仍然写入（须自行保证已清空）")
    args = ap.parse_args()
    if args.command == "plan":
        return cmd_plan()
    if args.command == "migrate":
        return cmd_migrate()
    if args.command == "bootstrap":
        return cmd_migrate()
    if args.command == "copy":
        return asyncio.run(_copy(args.force))
    if args.command == "verify":
        return asyncio.run(_verify())
    if args.command == "schema-verify":
        return asyncio.run(_schema_command(prune=False))
    if args.command == "schema-prune":
        return asyncio.run(_schema_command(prune=True))
    return cmd_prune_sql()


if __name__ == "__main__":
    sys.exit(main())
