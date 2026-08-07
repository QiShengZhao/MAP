"""单库 → 垂直多库的迁移工具（platform / catalog / order / support）。

策略：**每个物理库跑同一条 alembic 链（全量建表），数据只拷贝归属表**。
未被本库使用的表保持空表存在——不做按库裁剪的迁移链手术，升级动作对四个库
完全一致；「谁能查哪张表」由 tests/test_db_boundaries.py 在 CI 里守住。

连接串取自环境（与运行时同名）：
  DATABASE_URL           源库，同时继续作为 platform 库
  CATALOG_DATABASE_URL / ORDER_DATABASE_URL / SUPPORT_DATABASE_URL
未配置的目标库自动跳过（该域继续留在共享库，属合法灰度态）。

上线切换顺序（每切一个库都可以单独做）：
  1. 停写（或停整站）：docker compose stop api shop-catalog shop-order shop-support
  2. python scripts/split_databases.py migrate     # 目标库建全量表结构
  3. python scripts/split_databases.py copy        # 拷贝归属表数据
  4. python scripts/split_databases.py verify      # 行数一致才继续
  5. 配置 *_DATABASE_URL 后重启服务
  6. 观察无误后，用 `prune-sql` 输出的 SQL 手动清理源库中已搬走的表数据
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

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.domain.models import Base  # noqa: E402
from app.infra.db_bindings import (LOGICAL_DBS, PLATFORM, TABLE_DB,  # noqa: E402
                                   tables_of)

BATCH = 1000


def _url(db_name: str) -> str | None:
    if db_name == PLATFORM:
        return os.environ.get("DATABASE_URL", "")
    return os.environ.get(f"{db_name.upper()}_DATABASE_URL", "") or None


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
    """对每个已配置的目标库执行 alembic upgrade head（源库照常单独跑）。"""
    targets = _targets()
    if not targets:
        print("没有配置任何 *_DATABASE_URL，无事可做")
        return 0
    for db, url in targets.items():
        print(f"== alembic upgrade head @ {db} ==")
        r = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(BACKEND), env={**os.environ, "DATABASE_URL": url})
        if r.returncode != 0:
            print(f"!! {db} 迁移失败", file=sys.stderr)
            return r.returncode
    return 0


async def _count(conn, table: str) -> int:
    return await conn.scalar(text(f'SELECT COUNT(*) FROM "{table}"')) or 0


async def _copy_table(src, dst, table) -> int:
    cols = [c.name for c in table.columns]
    col_list = ", ".join(f'"{c}"' for c in cols)
    placeholders = ", ".join(f":{c}" for c in cols)
    insert = text(f'INSERT INTO "{table.name}" ({col_list}) '
                  f'VALUES ({placeholders})')
    copied = 0
    async with src.connect() as sc, dst.begin() as dc:
        result = await sc.stream(text(f'SELECT {col_list} FROM "{table.name}"'))
        async for chunk in result.mappings().partitions(BATCH):
            rows = [dict(r) for r in chunk]
            await dc.execute(insert, rows)
            copied += len(rows)
    return copied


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
                for name in tables_of(db):
                    table = Base.metadata.tables[name]
                    async with dst_engine.connect() as dc:
                        existing = await _count(dc, name)
                    if existing and not force:
                        print(f"  !! {name} 目标已有 {existing} 行，"
                              f"跳过（--force 覆盖前需自行清空）")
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
                        s, d = await _count(sc, name), await _count(dc, name)
                    ok = "OK " if s == d else "!!MISMATCH"
                    if s != d:
                        code = 1
                    print(f"  [{ok}] {name}: 源 {s} / 目标 {d}")
            finally:
                await dst_engine.dispose()
    finally:
        await src_engine.dispose()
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
    ap.add_argument("command",
                    choices=["plan", "migrate", "copy", "verify", "prune-sql"])
    ap.add_argument("--force", action="store_true",
                    help="copy：目标表非空时仍然写入（须自行保证已清空）")
    args = ap.parse_args()
    if args.command == "plan":
        return cmd_plan()
    if args.command == "migrate":
        return cmd_migrate()
    if args.command == "copy":
        return asyncio.run(_copy(args.force))
    if args.command == "verify":
        return asyncio.run(_verify())
    return cmd_prune_sql()


if __name__ == "__main__":
    sys.exit(main())
