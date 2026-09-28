"""站内搜索词落表（批次 C · C0）。

跟 ``analytics_events`` 分工：那边是行为日志（看板），这边是需求信号
（「搜了什么、命中几条、点了哪件」）。写入点在 ``/v1/shop/track``，
好让 catalog 不必跨库写 ORDER 表。
"""
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import ShopSearchQuery

_UNKNOWN_COUNT = -1
_MAX_COUNT = 1_000_000
_MAX_QUERY = 128


def normalize_query(raw: object) -> tuple[str, str]:
    """返回 (原文去空白截断, lower 压缩空白)。空串表示丢弃，不落表。"""
    text = " ".join(str(raw or "").split())
    if not text:
        return "", ""
    text = text[:_MAX_QUERY]
    return text, text.lower()


def parse_results_count(meta: dict | None) -> int:
    """未知 = -1；零命中 = 0。缺字段、坏类型、负数一律当未知。"""
    if not isinstance(meta, dict) or "results_count" not in meta:
        return _UNKNOWN_COUNT
    try:
        n = int(meta["results_count"])
    except (TypeError, ValueError):
        return _UNKNOWN_COUNT
    if n < 0:
        return _UNKNOWN_COUNT
    return min(n, _MAX_COUNT)


def _env() -> str:
    return (getattr(settings, "ENV", None) or "prod")[:8]


async def record_search(db, *, tenant_id: str, session_id: str,
                        meta: dict | None) -> ShopSearchQuery | None:
    query, norm = normalize_query((meta or {}).get("query"))
    if not norm:
        return None
    row = ShopSearchQuery(
        tenant_id=tenant_id,
        env=_env(),
        session_id=(session_id or "")[:64],
        query=query,
        query_norm=norm,
        results_count=parse_results_count(meta),
    )
    db.add(row)
    return row


async def record_search_click(db, *, tenant_id: str, session_id: str,
                              product_id: str, meta: dict | None) -> bool:
    """回填最近一条同 session、同词、尚未点击的搜索。先点生效，不覆盖。

    返回是否写上了。query 对不上或没有未点击行时静默跳过——点击丢失
    只是信号变弱，不能 4xx 挡住用户看商品。
    """
    pid = (product_id or (meta or {}).get("product_id") or "")[:36]
    _, norm = normalize_query((meta or {}).get("query"))
    if not pid or not norm:
        return False
    row = await db.scalar(
        select(ShopSearchQuery)
        .where(ShopSearchQuery.tenant_id == tenant_id,
               ShopSearchQuery.session_id == (session_id or "")[:64],
               ShopSearchQuery.query_norm == norm,
               ShopSearchQuery.clicked_product_id == "")
        .order_by(ShopSearchQuery.created_at.desc())
        .limit(1))
    if row is None:
        return False
    row.clicked_product_id = pid
    return True
