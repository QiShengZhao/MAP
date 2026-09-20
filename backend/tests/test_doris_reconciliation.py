"""3A2-4：PG↔Doris 对账测试（Data Quality Test）。

标记 ``@pytest.mark.integration``——需要真实 docker-compose 栈在跑
（postgres + doris-fe + doris-be）。

**CI 里怎么跳过**：``.github/workflows/ci.yml`` 现状是
``pytest tests/ -q ...``，不带 ``-m`` 过滤，本文件不依赖 CI 侧改动就能
安全跑过——``_require_stack`` autouse fixture 在模块级探测 Doris（MySQL
协议 9030）与 PG 是否可达，探测不到就整模块 ``pytest.skip()``（跳过，不
是失败/报错）。CI runner 没有这两个真实服务，预期路径就是"全部 skip"。
本机/预发环境要真的执行断言：起 docker-compose 栈 + 跑一轮
``apply_ddl.py``，再 ``pytest -m integration
tests/test_doris_reconciliation.py -v``（或不加 ``-m`` 直接跑这个文件，
pytest.ini 里 ``integration`` marker 已注册，不加 ``-m`` 过滤时该文件本身
的用例仍会执行，只是碰不到栈才 skip）。

对账逻辑：行数对账（PG 源表 vs Doris 对应表）+ 金额对账
（orders.total_cents 之和）。**对账不平 = 测试失败，不允许"先上线后补
账"**（batch3A-plan.md §4.3 关键约定：「对账不平 → 阻塞出口验收」）。
测试内部先真实跑一轮 ``pg_sync.run_all()``，保证看到的是同一个时间点的
一致快照，不是"凑巧之前跑过的陈旧数据"。
"""
from __future__ import annotations

import pytest

from thor.analytics import doris_client
from thor.analytics.ingest import pg_sync

pytestmark = pytest.mark.integration

_SKIP_REASON = (
    "Doris/PG 不可达——本用例需要真实 docker-compose 栈（postgres/"
    "doris-fe/doris-be）在跑，CI 环境预期跳过，不是失败")


def _doris_reachable() -> bool:
    return doris_client.ping()


def _pg_reachable() -> bool:
    try:
        conn = pg_sync.pg_connect()
        conn.close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="module", autouse=True)
def _require_stack():
    if not (_doris_reachable() and _pg_reachable()):
        pytest.skip(_SKIP_REASON)


@pytest.fixture(scope="module")
def synced():
    """跑一轮真实 PG→Doris 批同步，保证对账测试看到一致快照。"""
    return pg_sync.run_all(verbose=False)


def _pg_scalar(sql: str):
    conn = pg_sync.pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return list(row.values())[0]
    finally:
        conn.close()


def _doris_scalar(sql: str):
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return list(row.values())[0]
    finally:
        conn.close()


@pytest.mark.parametrize("pg_table,doris_table", [
    ("tenants", "dim_tenant"),
    ("users", "dim_user"),
    ("agent_defs", "dim_agent"),
    ("agent_versions", "dim_agent_version"),
    ("workflow_versions", "dim_workflow_version"),
    ("skill_versions", "dim_skill"),
    ("orders", "ods_orders"),
    ("order_items", "ods_order_items"),
    ("products", "ods_products"),
    ("erp_inventory", "ods_inventory"),
    ("customer_profiles", "ods_customers"),
    ("shop_funnel_events", "ods_shop_funnel_events"),
])
def test_row_count_reconciliation(synced, pg_table, doris_table):
    pg_n = _pg_scalar(f"SELECT COUNT(*) FROM {pg_table}")
    doris_n = _doris_scalar(f"SELECT COUNT(*) FROM {doris_table}")
    assert doris_n == pg_n, (
        f"{pg_table} -> {doris_table} 行数对不上：PG={pg_n} Doris={doris_n}")


def test_fact_outcomes_row_count_reconciliation(synced):
    pg_n = _pg_scalar("SELECT COUNT(*) FROM decision_outcomes")
    doris_n = _doris_scalar("SELECT COUNT(*) FROM fact_outcomes")
    assert doris_n == pg_n, (
        f"decision_outcomes -> fact_outcomes 行数对不上：PG={pg_n} "
        f"Doris={doris_n}")


def test_orders_amount_reconciliation(synced):
    """金额对账：orders.total_cents 之和必须逐分不差——不是"大致相符"。"""
    pg_total = _pg_scalar("SELECT COALESCE(SUM(total_cents),0) FROM orders")
    doris_total = _doris_scalar(
        "SELECT COALESCE(SUM(total_cents),0) FROM ods_orders")
    assert doris_total == pg_total, (
        f"orders.total_cents 求和对不上：PG={pg_total} Doris={doris_total}")


def test_order_items_line_amount_reconciliation(synced):
    """行级金额对账：order_items 的 (unit_price_cents*qty) 之和。"""
    pg_total = _pg_scalar(
        "SELECT COALESCE(SUM(unit_price_cents * qty),0) FROM order_items")
    doris_total = _doris_scalar(
        "SELECT COALESCE(SUM(unit_price_cents * qty),0) "
        "FROM ods_order_items")
    assert doris_total == pg_total, (
        f"order_items 行级金额求和对不上：PG={pg_total} Doris={doris_total}")


def test_dwd_order_item_detail_matches_ods(synced):
    """DWD 验证表行数不应超过 ods_order_items（LEFT JOIN 不丢行、不因
    JOIN 放大行数——INNER JOIN orders 理论上应与 ods_order_items 行数相等，
    因为 order_items 必属于某个 order，不存在孤儿行）。"""
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM dwd_order_item_detail")
            dwd_n = list(cur.fetchone().values())[0]
            cur.execute("SELECT COUNT(*) AS n FROM ods_order_items")
            ods_n = list(cur.fetchone().values())[0]
    finally:
        conn.close()
    assert dwd_n == ods_n, (
        f"dwd_order_item_detail 行数应等于 ods_order_items："
        f"dwd={dwd_n} ods={ods_n}")
