"""3A2-5：分析查询服务层雏形——3I2 Data API 的地基，本次只做两件事：

1. **谓词注入器**：统一入口 ``run_query()`` 强制拼 ``tenant_id`` + ``env``
   谓词；调用方给结构化 ``AnalyticsQuery``（表名 + 列 + GROUP BY），不给
   WHERE 子句字符串——WHERE 子句里唯一允许出现的过滤维度就是本模块自己
   拼的 tenant_id/env，杜绝「调用方传什么就拼什么」的 C-5 旁路模式复发
   （MAPstore/services/shop_erp/api.py:4690 stats_trend 用 service 会话旁路 RLS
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

3A6-3：加宽了两处，都是"结构化参数、非调用方字符串"的同一纪律——
``since``（``datetime`` 类型，非法字符串在类型层面就传不进来）与
``status_in``（值仍经 ``_quote_identifier_value`` 同一白名单字符集校验，
只是列名从 tenant_id/env 换成调用方通过 ``AnalyticsQuery.status_column``
声明的列）。分析端点第一批迁移（stats/overview、stats/trend）的查询函数
加在文件底部。

3A6-4（3A 收尾清单第②项）：加宽第三处——``AnalyticsQuery.extra_where``，
一段查询作者在源码里写死的固定 WHERE 片段（不是调用方字符串，跟
select_columns/group_by 同一信任级别），补 analytics/overview 端点迁移
（``ods_analytics_events``，见 ddl/008_ods_analytics_events.sql）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from thor.analytics import doris_client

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

    ``time_column``/``status_column``（3A6-3 新增）：声明 ``run_query()``
    的 ``since``/``status_in`` 参数各自作用在哪一列。同样是"查询作者预先
    声明列名，调用方只给值"的分工——列名永远不是调用方能控制的字符串。
    留空表示这个查询不支持对应的过滤维度（调用方传了会 ValueError，而不是
    悄悄忽略）。

    ``extra_where``（3A6-4 新增）：一段**查询作者在本文件里写死**的固定
    WHERE 片段（例如 ``"source = 'erp' AND event = 'page_view'"``）——不是
    调用方在运行时传入的字符串，是本模块源码里的字面量常量，跟
    ``select_columns``/``group_by``/``order_by`` 属于同一类"author-declared
    constant"，不违反"调用方不能传 SQL 片段"的纪律。analytics/overview 的
    10 个聚合口径都建立在同一张 ``ods_analytics_events`` 表上、只是
    source/event 取值不同，用这个字段避免给每个变体单开一套过滤机制。
    """
    table: str
    select_columns: tuple[str, ...]
    group_by: tuple[str, ...] = ()
    order_by: str = ""
    time_column: str = ""
    status_column: str = ""
    extra_where: str = ""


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
             env: str | None = None, since: datetime | None = None,
             status_in: tuple[str, ...] | None = None,
             limit: int = 1000) -> list[dict]:
    """唯一对外查询入口。``query`` 必须是本模块预先声明的 ``AnalyticsQuery``
    实例（结构化、无调用方可控的 SQL 片段）；``tenant_id``/``env``/
    ``since``/``status_in`` 是唯一允许调用方提供的过滤维度：

    - ``tenant_id``/``env`` 经 ``_tenant_env_predicate`` 拼接（原有约束）。
    - ``since``：必须是真正的 ``datetime.datetime`` 实例（类型层面拒绝调用
      方传字符串——不是"校验字符串格式"，是"这个参数压根不接受字符串"），
      作用列由 ``query.time_column`` 声明。
    - ``status_in``：值经 ``_quote_identifier_value`` 同一白名单字符集
      校验（与 tenant_id/env 相同的转义策略），作用列由
      ``query.status_column`` 声明。

    不接受任何其它 WHERE 条件。"""
    if not isinstance(query, AnalyticsQuery):
        raise RawSQLNotAllowed(
            "run_query() only accepts a predeclared AnalyticsQuery instance, "
            "not raw SQL or ad-hoc strings")
    where = _tenant_env_predicate(tenant_id=tenant_id, env=env)
    if since is not None:
        if not query.time_column:
            raise ValueError(
                f"AnalyticsQuery for table {query.table!r} declares no "
                f"time_column — since= is not supported for this query")
        if not isinstance(since, datetime):
            raise TypeError(
                "since must be a datetime.datetime instance — passing a "
                "caller-supplied string is exactly the C-5 bypass shape "
                "this module refuses to reopen")
        where += (f" AND {query.time_column} >= "
                 f"'{since.strftime('%Y-%m-%d %H:%M:%S')}'")
    if status_in is not None:
        if not query.status_column:
            raise ValueError(
                f"AnalyticsQuery for table {query.table!r} declares no "
                f"status_column — status_in= is not supported for this "
                f"query")
        if not status_in:
            raise ValueError("status_in must be non-empty when provided")
        values = ", ".join(_quote_identifier_value(v) for v in status_in)
        where += f" AND {query.status_column} IN ({values})"
    if query.extra_where:
        # author-declared 固定片段（见 AnalyticsQuery.extra_where 文档字符
        # 串）——直接拼接，不经 _quote_identifier_value：它本来就不是一个
        # "值"，是查询作者写的 SQL 条件表达式，跟 select_columns/group_by/
        # order_by 同一信任级别（模块源码常量，非调用方输入）。
        where += f" AND ({query.extra_where})"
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


def doris_reachable() -> bool:
    """探活封装——调用方（MAPstore/services/shop_erp/api.py 的降级路径）不必直接
    依赖 ``analytics.doris_client``，只经这一层。"""
    return doris_client.ping()


def raw_sql(*_args: Any, **_kwargs: Any) -> None:
    """占位哨兵：任何试图"传一段 SQL 进来跑"的调用点都应该改用
    ``run_query()`` + 一个新声明的 ``AnalyticsQuery``。这个函数存在的唯一
    目的是让"我要不要在这里加个透传 SQL 的口子"这个念头在 grep 到
    ``raw_sql`` 时直接撞见一个 fail-loud 的答案，而不是无声地被绕过。"""
    raise RawSQLNotAllowed(
        "thor.data.analytics.service forbids passing through raw SQL (C-5 "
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


# ------------------------------------------------------- 3A6-3 分析端点第一批
# 两个查询都读 dwd_order_item_detail（3A7-2 ODS→DWD 验证表，见
# ddl/004_dwd_tables.sql）：order_item 级宽表，已经把 order_status/env/
# tenant_id/qty/unit_price_cents 摊平在同一行，不需要调用方再拼 JOIN。
#
# 两处都**不**用 net_amount_cents（= unit_price_cents*qty - discount_cents
# 的预计算列）——原 PG 端点算 GMV 用的是 qty*unit_price_cents（不扣行折
# 扣），直接照抄 net_amount_cents 会让迁移后的数字比现网口径小，是那类
# "看着更像对的数、实际是另一个错误"的静默改口径，本次严格保口径不改。
STATS_TREND_DAILY = AnalyticsQuery(
    table="dwd_order_item_detail",
    select_columns=("dt", "SUM(qty) AS total_qty",
                    "SUM(unit_price_cents * qty) AS total_gmv_cents"),
    group_by=("dt",),
    order_by="dt",
    time_column="order_created_at",
    status_column="order_status",
)


def stats_trend_daily(tenant_id: str, *, since: datetime,
                      status_in: tuple[str, ...],
                      limit: int = 90) -> list[dict]:
    """近 N 日销售趋势（按日聚合 qty/GMV）。

    迁自 MAPstore/services/shop_erp/api.py::stats_trend——**这是本任务要治的 C-5
    先例本体**：原实现开一个 ``session_factory()`` 服务级会话（
    ``app.is_service='true'``，旁路 RLS），再手工按 ``Product.tenant_id``
    过滤。现在走这个函数 → ``run_query()`` 的强制谓词入口，tenant_id 由
    ``_tenant_env_predicate`` 拼死，调用方（HTTP 端点层）不再有任何自行
    拼接 WHERE 的空间，也不再需要开一个能看见全租户数据的旁路会话。

    ``env="prod"``：原 PG 查询显式 ``Order.is_test.is_(False)``，排除仿真
    单，这里同口径传 env='prod'（dwd_order_item_detail.env 派生自
    orders.is_test，见 ddl/003_ods_tables.sql 顶部注释）。
    """
    return run_query(STATS_TREND_DAILY, tenant_id=tenant_id, env="prod",
                     since=since, status_in=status_in, limit=limit)


STATS_OVERVIEW_PRODUCT_SALES = AnalyticsQuery(
    table="dwd_order_item_detail",
    select_columns=("product_id", "SUM(qty) AS total_qty",
                    "SUM(unit_price_cents * qty) AS total_gmv_cents"),
    group_by=("product_id",),
    time_column="order_created_at",
    status_column="order_status",
)


def stats_overview_product_sales(tenant_id: str, *, since: datetime,
                                 status_in: tuple[str, ...],
                                 limit: int = 100_000) -> list[dict]:
    """近 30 日各商品销量/GMV，供 stats_overview 算 sold_30d/gmv_cents/
    top_products 排序基数。

    ``env`` 故意留空（不传）——原 PG 查询**没有** ``is_test`` 过滤，现网
    stats_overview 口径本就包含仿真单（与同文件 stats_trend 的口径不一致，
    是既有行为，这次原样保留，不顺手"统一"，差异记入 3I0 Metric Registry
    口径清单，不在本任务改）。

    ``limit`` 默认拉高到 10 万——原 PG 查询按 product_id 分组无 LIMIT，
    ``run_query()`` 机制上总会加 LIMIT，用一个远超真实商品数的值等效于
    "不截断"，避免大商品库租户被静默截断（那正是本仓最忌讳的"静默做错
    事"）。
    """
    return run_query(STATS_OVERVIEW_PRODUCT_SALES, tenant_id=tenant_id,
                     env=None, since=since, status_in=status_in, limit=limit)


# --------------------------------------------------- 3A6-4 analytics/overview
# 3A 收尾清单第②项：补齐第三个分析端点（MAPstore/services/shop_erp/api.py::
# analytics_overview）的 Doris 查询服务层。全部 10 个聚合都读同一张
# ``ods_analytics_events``（ddl/008_ods_analytics_events.sql）——统一埋点
# 表，source='erp' 是商家段、source='shopfront' 是买家段。
#
# env 固定传 "prod"：ods_analytics_events 批同步时 env 列本身就固定写
# 'prod'（该表没有原生 env/is_test 列，见 008 号 DDL 头注释），这里显式传
# "prod" 而不是 None，是为了让"这条查询的 env 维度是什么口径"在调用点可读
# ——即使当前是纯 no-op 过滤（因为源头就只有一种取值），也不留一个"到底
# 筛不筛"要去翻 DDL 才能确认的空白。
#
# tenant_id 由调用方（MAPstore/services/shop_erp/api.py::analytics_overview）决定传
# 什么值——ERP 段传发起请求的商户自己的 tenant_id；买家段传
# ``MAPstore.services.shop_common.platform_tenant_id()``（平台自营租户 id，买家段
# 本就是"平台商城全量"口径，不是本商户自己的数据，见该端点文档字符串）。
# 本模块不对"哪种业务语义该传哪个 tenant_id"做任何特判——run_query() 的
# "每次查询都必须有非空 tenant_id"这条纪律统一适用，调用方想查哪个租户就
# 传哪个，服务层只管把这一个值强制拼进 WHERE，不因为"这次语义是全量"就开
# 一个不需要 tenant_id 的口子（那正是 C-5 教训要堵的旁路形状）。
def _source_count_query(*, source: str, event: str = "") -> AnalyticsQuery:
    """构造"某 source（+可选某 event）下的总行数"查询——
    erp_page_views/buyer_page_views/buyer_searches/erp_active_users 四个
    指标共用同一个 COUNT 形状，只是 source/event/SELECT 表达式不同，用这个
    小构造函数收敛，避免每个都手写一遍 extra_where 拼接容易漏改。
    ``source``/``event`` 是调用点传入的字面量（见下面几个常量定义），不是
    运行时调用方能控制的字符串。"""
    where = f"source = '{source}'"
    if event:
        where += f" AND event = '{event}'"
    return AnalyticsQuery(
        table="ods_analytics_events",
        select_columns=("COUNT(*) AS cnt",),
        time_column="created_at",
        extra_where=where,
    )


def _source_event_group_query(*, source: str, extra: str = "") -> AnalyticsQuery:
    """构造"某 source 下按 event 分组计数"查询——erp_events（商家端事件
    分布）与 funnel（买家端转化漏斗）共用同一形状。"""
    where = f"source = '{source}'"
    if extra:
        where += f" AND {extra}"
    return AnalyticsQuery(
        table="ods_analytics_events",
        select_columns=("event", "COUNT(*) AS cnt"),
        group_by=("event",),
        time_column="created_at",
        extra_where=where,
    )


ERP_PAGE_VIEWS = _source_count_query(source="erp", event="page_view")
ERP_ACTIVE_USERS = AnalyticsQuery(
    table="ods_analytics_events",
    select_columns=("COUNT(DISTINCT actor) AS cnt",),
    time_column="created_at",
    extra_where="source = 'erp'",
)
ERP_EVENT_COUNTS = _source_event_group_query(source="erp")
ERP_TOP_PAGES = AnalyticsQuery(
    table="ods_analytics_events",
    select_columns=("path", "COUNT(*) AS cnt"),
    group_by=("path",),
    order_by="cnt DESC",
    time_column="created_at",
    extra_where="source = 'erp' AND event = 'page_view' AND path != ''",
)
# dt 是 ods_analytics_events 的物理分区列（DATE(created_at)，批同步时算
# 好），直接 GROUP BY dt 不需要再对 created_at 做 DATE() 转换——同
# STATS_TREND_DAILY 的处理。
ERP_PV_BY_DAY = AnalyticsQuery(
    table="ods_analytics_events",
    select_columns=("dt", "COUNT(*) AS cnt"),
    group_by=("dt",),
    order_by="dt",
    time_column="created_at",
    extra_where="source = 'erp' AND event = 'page_view'",
)

BUYER_PAGE_VIEWS = _source_count_query(source="shopfront", event="page_view")
BUYER_SEARCHES = _source_count_query(source="shopfront", event="search")
BUYER_EVENT_COUNTS = _source_event_group_query(source="shopfront")
# meta 是 STRING 列（JSON 序列化文本，见 008 号 DDL），用 get_json_string()
# 取字段——GROUP BY 用与 SELECT 里一致的完整表达式而不是别名，避免依赖
# "GROUP BY 别名"这种方言差异行为（Doris/MySQL 支持，但显式表达式更稳）。
# 原 PG 实现对 meta 缺失 product_id/query 的行不是在 SQL 里排除，而是拿到
# 结果后在 Python 侧 ``if pid``/``if q`` 过滤（MAPstore/services/shop_erp/api.py
# analytics_overview）——这意味着"取 TOP 10 之后再过滤空值"，理论上可能让
# 有效结果少于 10 条。这是原实现已有的行为，本次迁移原样保留（不顺手在
# SQL 层加 WHERE product_id IS NOT NULL "修好"它——那是静默改口径，即使
# 修的方向是对的，也不是这次迁移的授权范围）。
BUYER_TOP_PRODUCTS = AnalyticsQuery(
    table="ods_analytics_events",
    select_columns=("get_json_string(meta, '$.product_id') AS product_id",
                    "COUNT(*) AS cnt"),
    group_by=("get_json_string(meta, '$.product_id')",),
    order_by="cnt DESC",
    time_column="created_at",
    extra_where="source = 'shopfront' AND event = 'product_view'",
)
BUYER_TOP_SEARCHES = AnalyticsQuery(
    table="ods_analytics_events",
    select_columns=("get_json_string(meta, '$.query') AS query",
                    "COUNT(*) AS cnt"),
    group_by=("get_json_string(meta, '$.query')",),
    order_by="cnt DESC",
    time_column="created_at",
    extra_where="source = 'shopfront' AND event = 'search'",
)


def analytics_overview_erp(tenant_id: str, *, since: datetime) -> dict:
    """analytics/overview 端点 ERP 段（商家自己的使用行为）全部聚合，一次
    发起 5 条 ``run_query()`` 调用，每条都各自强制拼 ``tenant_id`` 谓词
    ——``tenant_id`` 就是发起请求的商户自己的 tenant_id（调用方传值）。

    返回结构对齐调用方（MAPstore/services/shop_erp/api.py::analytics_overview）原
    有的取数形状，未经过任何格式化——把"Doris 行 → 响应 JSON 字段"的整形
    留给端点层做（跟 stats_trend_daily/stats_overview_product_sales 的既有
    分工一致：service 层只管取数，端点层管拼响应）。
    """
    pv = run_query(ERP_PAGE_VIEWS, tenant_id=tenant_id, env="prod",
                   since=since, limit=1)
    au = run_query(ERP_ACTIVE_USERS, tenant_id=tenant_id, env="prod",
                   since=since, limit=1)
    events = run_query(ERP_EVENT_COUNTS, tenant_id=tenant_id, env="prod",
                       since=since, limit=1000)
    top_pages = run_query(ERP_TOP_PAGES, tenant_id=tenant_id, env="prod",
                          since=since, limit=10)
    pv_by_day = run_query(ERP_PV_BY_DAY, tenant_id=tenant_id, env="prod",
                          since=since, limit=1000)
    return {
        "page_views": int(pv[0]["cnt"]) if pv else 0,
        "active_users": int(au[0]["cnt"]) if au else 0,
        "events": events,
        "top_pages": top_pages,
        "pv_by_day": pv_by_day,
    }


def analytics_overview_buyer(tenant_id: str, *, since: datetime) -> dict:
    """analytics/overview 端点买家段（商城访客行为）全部聚合。

    ``tenant_id`` 由调用方传入——原 PG 实现的买家段查询**不筛 tenant_id**
    （见 MAPstore/services/shop_erp/api.py::analytics_overview 文档字符串："买家段
    为平台商城全量"），但 analytics_events 里所有 source='shopfront' 的行
    实际上都只会写一个 tenant_id（平台自营租户，
    ``MAPstore.services.shop_order.api`` 埋点写入时用的是
    ``platform_tenant_id()``，唯一写入点，见该模块），所以传平台自营租户
    id 作为 tenant_id 参数，在结果集合上与"不筛"完全等价——同时不需要在
    ``run_query()`` 里为"这次不筛租户"开一个特例口子（那正是 C-5 教训要堵
    的旁路形状：一旦"某些查询可以不筛租户"成为合法路径，就总有人会在不该
    用的地方也传"不筛"）。调用方（端点层）负责决定传商户自己的 tenant_id
    还是平台自营租户 id，本函数不关心这个决定背后的业务语义。
    """
    pv = run_query(BUYER_PAGE_VIEWS, tenant_id=tenant_id, env="prod",
                   since=since, limit=1)
    sr = run_query(BUYER_SEARCHES, tenant_id=tenant_id, env="prod",
                   since=since, limit=1)
    funnel = run_query(BUYER_EVENT_COUNTS, tenant_id=tenant_id, env="prod",
                       since=since, limit=1000)
    top_products = run_query(BUYER_TOP_PRODUCTS, tenant_id=tenant_id,
                             env="prod", since=since, limit=10)
    top_searches = run_query(BUYER_TOP_SEARCHES, tenant_id=tenant_id,
                             env="prod", since=since, limit=10)
    return {
        "page_views": int(pv[0]["cnt"]) if pv else 0,
        "searches": int(sr[0]["cnt"]) if sr else 0,
        "funnel": funnel,
        "top_products": top_products,
        "top_searches": top_searches,
    }
