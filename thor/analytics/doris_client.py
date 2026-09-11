"""Doris 连接配置的单一事实源（MySQL 线协议，FE query_port）。

只做连接参数的集中管理——不是 ORM/连接池框架。apply_ddl.py、
ingest/routine_load.py、ingest/pg_sync.py、app/analytics/service.py、
tests/test_doris_reconciliation.py 都从这里取连接参数，避免每处各写一份
host/port/database 默认值然后互相漂移（同 app.config 的既有教训）。

环境变量（均有本机 compose 的默认值兜底，生产/CI 覆盖）：
    DORIS_HOST      默认 127.0.0.1（本机 compose 发布的宿主端口）
    DORIS_QUERY_PORT 默认 9030（FE query_port，见 docker-compose.yml doris-fe）
    DORIS_USER      默认 root（镜像首次启动的默认账号，无密码）
    DORIS_PASSWORD  默认空串
    DORIS_DATABASE  默认 thor_analytics（见 ddl/000_database.sql）
"""
from __future__ import annotations

import os

DORIS_HOST = os.environ.get("DORIS_HOST", "127.0.0.1")
DORIS_QUERY_PORT = int(os.environ.get("DORIS_QUERY_PORT", "9030"))
DORIS_USER = os.environ.get("DORIS_USER", "root")
DORIS_PASSWORD = os.environ.get("DORIS_PASSWORD", "")
DORIS_DATABASE = os.environ.get("DORIS_DATABASE", "thor_analytics")

# 容器内网地址（analytics 摄取任务如果本身跑在 compose 网络里的容器中，
# 应该用这个而不是 DORIS_HOST）——本仓摄取脚本目前设计为从宿主
# （.venv-test）直接跑，走宿主发布端口，这个常量留给未来把摄取任务也
# 装进 compose 服务时切换。
DORIS_INTERNAL_HOST = os.environ.get("DORIS_INTERNAL_HOST", "doris-fe")
DORIS_INTERNAL_QUERY_PORT = int(
    os.environ.get("DORIS_INTERNAL_QUERY_PORT", "9030"))


def connect(database: str | None = None, *, connect_timeout: int = 10):
    """开一个 pymysql 连接。``database=""`` 时不选库（建库前的第一次连接用）。

    调用方负责 close()（或用 ``with connect(...) as conn:``——pymysql
    Connection 本身支持上下文管理器协议）。
    """
    import pymysql

    return pymysql.connect(
        host=DORIS_HOST,
        port=DORIS_QUERY_PORT,
        user=DORIS_USER,
        password=DORIS_PASSWORD,
        database=database if database is not None else DORIS_DATABASE,
        charset="utf8mb4",
        connect_timeout=connect_timeout,
        cursorclass=pymysql.cursors.DictCursor,
    )


def ping(*, timeout: int = 3) -> bool:
    """探活：能连上 FE 且能跑一个 SELECT 1 才算真的活着（TCP 连通 != 服务
    就绪，Doris FE 在选主/回放元数据期间端口已开但查询会报错）。"""
    try:
        conn = connect(database="", connect_timeout=timeout)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            return True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False
