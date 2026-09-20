"""3A2-2：按序执行 backend/analytics/ddl/ 下的全部 .sql 文件。

用法（从仓库根或 backend/ 目录均可，脚本自己算路径）::

    .venv-test/Scripts/python.exe backend/analytics/ddl/apply_ddl.py
    .venv-test/Scripts/python.exe backend/analytics/ddl/apply_ddl.py --show-tables

幂等：全部 DDL 都是 ``CREATE ... IF NOT EXISTS``，重复执行不报错、不重建。
执行顺序 = 文件名排序（000_database.sql 必须最先跑，建库；之后
001_dim_tables.sql / 002_fact_tables.sql / 003_ods_tables.sql /
004_dwd_tables.sql / 005_materialized_views.sql / 006_storage_policy.sql
靠数字前缀保证依赖顺序——MV 依赖 fact 表已建好，DWD 目前只是建表本身
不含数据依赖但保持在 ODS 之后以防未来加 INSERT SELECT 校验）。

语句切分：按顶层分号切分，用一个小状态机跳过字符串字面量
（''/""/``）里的分号，不依赖任何 SQL parser 依赖包。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

DDL_DIR = Path(__file__).resolve().parent

# 让脚本无论从哪个 cwd 调用都能 import backend/analytics/doris_client.py。
_BACKEND_DIR = DDL_DIR.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from thor.analytics import doris_client  # noqa: E402


def split_statements(sql_text: str) -> list[str]:
    """按顶层 ``;`` 切分多条语句，跳过字符串字面量与行注释里的分号。"""
    statements: list[str] = []
    buf: list[str] = []
    in_string: str | None = None  # 当前处于哪种引号内（None=不在字符串里）
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        if in_string:
            buf.append(ch)
            if ch == in_string:
                # 支持成对引号转义（''/""）：下一字符是同一种引号则跳过
                if i + 1 < n and sql_text[i + 1] == in_string:
                    buf.append(sql_text[i + 1])
                    i += 2
                    continue
                in_string = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_string = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and sql_text[i:i + 2] == "--":
            # 行注释：跳到行尾（不进 buf，避免残留 -- 干扰）
            nl = sql_text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def apply_file(conn, path: Path, *, verbose: bool = True) -> int:
    text = path.read_text(encoding="utf-8")
    statements = split_statements(text)
    executed = 0
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
            executed += 1
    conn.commit()
    if verbose:
        print(f"[apply_ddl] {path.name}: {executed} statement(s) executed")
    return executed


def apply_all(*, verbose: bool = True) -> int:
    sql_files = sorted(DDL_DIR.glob("*.sql"))
    if not sql_files:
        raise RuntimeError(f"no .sql files found under {DDL_DIR}")

    # 第一条语句（000_database.sql 的 CREATE DATABASE）必须在不选库的连接上
    # 跑；之后的文件都在目标库连接上跑。
    conn = doris_client.connect(database="")
    try:
        total = 0
        for path in sql_files:
            if path.name == "000_database.sql":
                total += apply_file(conn, path, verbose=verbose)
                conn.select_db(doris_client.DORIS_DATABASE)
                continue
            total += apply_file(conn, path, verbose=verbose)
        return total
    finally:
        conn.close()


def show_tables() -> list[str]:
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES")
            rows = cur.fetchall()
        # DictCursor 返回的 key 是 "Tables_in_<db>"
        return [next(iter(r.values())) for r in rows]
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show-tables", action="store_true",
                        help="执行完 DDL 后打印 SHOW TABLES 结果")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将要执行的语句数，不连接 Doris")
    args = parser.parse_args()

    if args.dry_run:
        for path in sorted(DDL_DIR.glob("*.sql")):
            n = len(split_statements(path.read_text(encoding="utf-8")))
            print(f"[dry-run] {path.name}: {n} statement(s)")
        return

    if not doris_client.ping():
        print(f"[apply_ddl] FATAL: Doris FE not reachable at "
              f"{doris_client.DORIS_HOST}:{doris_client.DORIS_QUERY_PORT} "
              f"— is the docker-compose stack up?", file=sys.stderr)
        sys.exit(1)

    total = apply_all()
    print(f"[apply_ddl] done, {total} statement(s) total")

    if args.show_tables:
        tables = show_tables()
        print(f"[apply_ddl] SHOW TABLES ({len(tables)} total):")
        for t in tables:
            print(f"  - {t}")


if __name__ == "__main__":
    main()
