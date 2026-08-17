"""3A2-5：分析查询服务层雏形——3I2 Data API 的地基，本次只做两件事：

1. **谓词注入器**：统一入口 ``run_query()`` 强制拼 ``tenant_id`` + ``env``
   谓词；调用方给结构化 ``AnalyticsQuery``（表名 + 列 + GROUP BY），不给
   WHERE 子句字符串——WHERE 子句里唯一允许出现的过滤维度就是本模块自己
   拼的 tenant_id/env，杜绝「调用方传什么就拼什么」的 C-5 旁路模式复发
   （services/shop_erp/api.py:4690 stats_trend 用 service 会话旁路 RLS
   后手工过滤的教训——那次的病灶正是"过滤逻辑分散在调用方"）。
2. **一个示例查询函数**：``tenant_daily_cost()``，对应
   ``ddl/005_materialized_views.sql`` 的 ``mv_tenant_daily_cost``（示例
   直接查明细表 ``fact_model_calls`` 走同一套聚合口径，不查 MV 本身——
   查 MV 还是查明细表是取数策略问题，机制层面两者走的是同一个
   ``run_query()`` 入口，验证的是入口本身而不是"该不该走 MV 加速"，那是
   3I2 Data API 的取数策略范围）。

3A2-5 的边界很窄：不做缓存、不做分页游标、不做多表 JOIN 的通用构造器——
真正的 Data API（12 个统计端点全量迁入、SignalSpec 供数、Metric Registry
口径统一）是 3I 的范围（plan.md §6.5）。本模块只证明"强制谓词 + 禁止裸
SQL"这个约束在机制上能立住，后续在此基础上加宽。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from analytics import doris_client

# tenant_id/env 在本仓的取值范围本就很窄（UUID 风格 ID、"prod"/"sim"
# 二选一），不需要造一个通用 SQL 转义函数——把输入面收紧到"只有这个字符
# 集能通过"，就是把注入面直接消灭掉，比"转义所有特殊字符"更强的保证。
_SAFE_IDENTIFIER_VALUE = re.compile(r"^[A-Za-z0-9_\-]+$")
_SAFE_ENV_VALUES = ("prod", "sim")


class RawSQLNotAllowed(Exception):
    """调用方想直接传一段 SQL 字符串进来时抛这个——fail loud，不是「悄悄
    拒绝但看起来像成功了」。C-5 教训：分析查询的旁路从来不是一次性写错，
    是"这个口子留着，以后总有人用它抄近道"，所以连一个「传字符串也能跑」
    的入口都不留。"""


@dataclass(frozen=True)
class AnalyticsQuery:
    """一个受控查询定义：表名 + 允许暴露的列表达式 + 可选 GROUP BY。

    ``select_columns``/``group_by`` 是本模块内部预先声明好的常量（见文件
    底部 ``TENANT_DAILY_COST`` 等），不是调用方在运行时传入的字符串——
    调用方只能传 ``tenant_id``/``env``/``limit`` 这三个值语义的参数，
    拼不出任意 SQL 片段。
    """
    table: str
    select_columns: tuple[str, ...]
    group_by: tuple[str, ...] = ()
    order_by: str = ""


def _quote_identifier_value(value: str) -> str:
    if not _SAFE_IDENTIFIER_VALUE.fullmatch(value):
        raise ValueError(
            f"invalid identifier value {value!r} — tenant_id/env must match "
            f"{_SAFE_IDENTIFIER_VALUE.pattern}")
    return f"'{value}'"


def _tenant_env_predicate(*, tenant_id: str, env: str | None) -> str:
    """强制拼租户 + env 谓词——全模块唯一允许产生 WHERE 子句片段的函数。
    ``tenant_id`` 必填且非空：分析查询没有"查全部租户"这回事，那正是
    RLS 旁路复发的入口形状。"""
    if not tenant_id:
        raise ValueError(
            "tenant_id is required for every analytics query — there is no "
            "cross-tenant query path in this service layer")
    clauses = [f"tenant_id = {_quote_identifier_value(tenant_id)}"]
    if env is not None:
        if env not in _SAFE_ENV_VALUES:
            raise ValueError(
                f"unknown env {env!r}, must be one of {_SAFE_ENV_VALUES}")
        clauses.append(f"env = {_quote_identifier_value(env)}")
    return " AND ".join(clauses)


def run_query(query: AnalyticsQuery, *, tenant_id: str,
             env: str | None = None, limit: int = 1000) -> list[dict]:
    """唯一对外查询入口。``query`` 必须是本模块预先声明的 ``AnalyticsQuery``
    实例（结构化、无调用方可控的 SQL 片段）；``tenant_id``/``env`` 是唯一
    允许调用方提供的过滤维度，经 ``_tenant_env_predicate`` 拼接，不接受
    任何其它 WHERE 条件。"""
    if not isinstance(query, AnalyticsQuery):
        raise RawSQLNotAllowed(
            "run_query() only accepts a predeclared AnalyticsQuery instance, "
            "not raw SQL or ad-hoc strings")
    where = _tenant_env_predicate(tenant_id=tenant_id, env=env)
    cols = ", ".join(query.select_columns)
    sql = f"SELECT {cols} FROM {query.table} WHERE {where}"
    if query.group_by:
        sql += " GROUP BY " + ", ".join(query.group_by)
    if query.order_by:
        sql += f" ORDER BY {query.order_by}"
    sql += f" LIMIT {int(limit)}"

    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return list(cur.fetchall())
    finally:
        conn.close()


def raw_sql(*_args: Any, **_kwargs: Any) -> None:
    """占位哨兵：任何试图"传一段 SQL 进来跑"的调用点都应该改用
    ``run_query()`` + 一个新声明的 ``AnalyticsQuery``。这个函数存在的唯一
    目的是让"我要不要在这里加个透传 SQL 的口子"这个念头在 grep 到
    ``raw_sql`` 时直接撞见一个 fail-loud 的答案，而不是无声地被绕过。"""
    raise RawSQLNotAllowed(
        "app.analytics.service forbids passing through raw SQL (C-5 "
        "lesson) — declare a new AnalyticsQuery constant instead")


# ---------------------------------------------------------------- 示例查询
# 对应 ddl/005_materialized_views.sql 的 mv_tenant_daily_cost（同一份
# tenant×日成本聚合口径，示例直查明细表）。
TENANT_DAILY_COST = AnalyticsQuery(
    table="fact_model_calls",
    select_columns=(
        "dt",
        "SUM(cost_usd) AS total_cost_usd",
        "SUM(tokens_in) AS total_tokens_in",
        "SUM(tokens_out) AS total_tokens_out",
        "COUNT(*) AS call_count",
    ),
    group_by=("dt",),
    order_by="dt DESC",
)


def tenant_daily_cost(tenant_id: str, *, env: str | None = None,
                      limit: int = 90) -> list[dict]:
    """示例查询函数：某租户最近 N 天按日成本。3A2-5 交付范围内唯一的具体
    查询——证明"强制谓词 + 禁止裸 SQL"这套机制能撑起一个真实查询，不代表
    12 个统计端点已经迁移完（那是 3A6-3/3B 起逐步做的事）。"""
    return run_query(TENANT_DAILY_COST, tenant_id=tenant_id, env=env,
                     limit=limit)
