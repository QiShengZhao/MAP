"""统一分析取数面（3I2/3I3）。

``service.run_query`` 是受控 Doris 查询构造器；本模块在它之上提供真正的
Data API 边界：指标必须先在 Metric Registry 登记、每次请求必须带租户和
环境、缓存和限流由同一个入口负责，并记录延迟/命中率。端点层不应该再为
每个统计接口创建自己的 Redis key 或把 SQL 直接交给 Doris。

Metric Registry 的 ORM/迁移由 3I0 负责。本模块故意只依赖一个很小的
``resolve(name)`` 适配接口，因而可以在 Registry 服务落地前运行，也不会
把 metric_models 或 DDL 的实现细节耦合进取数层。
"""
from __future__ import annotations

import logging
import inspect
import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping

from . import service

log = logging.getLogger("analytics.data_api")


class DataAPIError(Exception):
    """Data API 基础异常。"""


class MetricNotRegistered(DataAPIError):
    """调用了不存在或未生效的 Registry 指标。"""


class TenantContextRequired(DataAPIError):
    """分析查询缺少租户或环境上下文。"""


class RateLimitExceeded(DataAPIError):
    """租户超过 Data API 频控。"""


# These are response contracts, not metric definitions.  The ADS/DWS query is
# allowed to evolve independently, but an endpoint must never silently return
# a row list where callers expect its established JSON document.  A missing
# field therefore fails loudly and lets the explicitly enabled PG fallback
# handle the request during migration.
ENDPOINT_RESPONSE_KEYS: dict[str, frozenset[str]] = {
    "commerce_overview": frozenset({
        "channel", "channel_state", "products", "inventory", "orders",
        "exceptions", "last_order_at",
    }),
    "crm_overview": frozenset({
        "total_contacts", "at_risk", "open_tasks", "by_status",
    }),
    "settlement_report": frozenset({"currency", "rows", "totals"}),
    "agent_metrics": frozenset({"metrics"}),
    "platform_overview": frozenset({
        "tenants", "users", "disabled_users", "active_runs", "total_runs",
        "agent_active_runs", "agent_total_runs", "total_tokens",
        "paused_tenants", "shop",
    }),
}


def shape_endpoint_response(metric: str, value: Any) -> Any:
    """Validate/shape a Registry result against a legacy endpoint contract.

    Registry-backed endpoint metrics currently expose aggregate rows.  Those
    rows do not contain the dimensions needed by the six legacy documents
    (e.g. CRM status or settlement periods), so fabricating empty nested
    objects would be data loss.  Until the owning DWS/ADS adapter exposes the
    contract, reject the result with an actionable error; the route may then
    use its explicitly configured legacy fallback.

    Tests and a future structured adapter may provide a complete mapping.  It
    is returned unchanged so old-vs-new JSON comparisons remain byte-for-byte
    semantic deep equality rather than a lossy re-encoding.
    """
    if (metric == "commerce_overview" and isinstance(value, list)
            and (not value or (isinstance(value[0], Mapping)
                               and "channel" in value[0]))):
        rows = [dict(row) for row in value if isinstance(row, Mapping)]
        if not rows:
            return {
                "channel": "own_store", "channel_state": "connected",
                "products": {"active": 0},
                "inventory": {"available": 0, "reserved": 0, "low_stock": 0},
                "orders": {"by_status": {}, "awaiting_payment": 0,
                           "awaiting_fulfillment": 0, "in_transit": 0,
                           "completed": 0},
                "exceptions": {"failed_listing": 0, "failed_collection": 0},
                "last_order_at": None,
            }
        first = rows[0]
        if "channel" not in first:
            raise DataAPIError(
                "commerce_overview ADS/DWS adapter cannot preserve legacy response contract")
        statuses = {str(row.get("order_status")): int(row.get("order_count") or 0)
                    for row in rows if row.get("order_status")}
        return {
            "channel": first.get("channel", "own_store"),
            "channel_state": first.get("channel_state", "connected"),
            "products": {"active": int(first.get("active_products") or 0)},
            "inventory": {
                "available": int(first.get("inventory_available") or 0),
                "reserved": int(first.get("inventory_reserved") or 0),
                "low_stock": int(first.get("inventory_low_stock") or 0),
            },
            "orders": {
                "by_status": statuses,
                "awaiting_payment": statuses.get("pending_payment", 0),
                "awaiting_fulfillment": statuses.get("paid", 0),
                "in_transit": statuses.get("shipped", 0),
                "completed": statuses.get("delivered", 0),
            },
            "exceptions": {
                "failed_listing": int(first.get("failed_listing") or 0),
                "failed_collection": int(first.get("failed_collection") or 0),
            },
            "last_order_at": first.get("last_order_at"),
        }
    if (metric == "crm_overview" and isinstance(value, list)
            and (not value or (isinstance(value[0], Mapping)
                               and "total_contacts" in value[0]))):
        rows = [dict(row) for row in value if isinstance(row, Mapping)]
        first = rows[0] if rows else {}
        return {
            "total_contacts": int(first.get("total_contacts") or 0),
            "at_risk": int(first.get("at_risk") or 0),
            "open_tasks": int(first.get("open_tasks") or 0),
            "by_status": {
                str(row["contact_status"]): int(row.get("contact_status_count") or 0)
                for row in rows if row.get("contact_status")
            },
        }
    if (metric == "settlement_report" and isinstance(value, list)
            and (not value or (isinstance(value[0], Mapping)
                               and "period" in value[0]))):
        rows = [dict(row) for row in value if isinstance(row, Mapping)]
        fields = ("sales_cents", "commission_cents", "refund_cents",
                  "commission_refund_cents", "payout_cents",
                  "payout_reversal_cents", "net_cents")
        public_rows = [{key: row.get(key) for key in (
            "period", *fields, "net_rate", "commission_rate")} for row in rows]
        totals = {field: sum(int(row.get(field) or 0) for row in rows)
                  for field in fields}
        sales = totals["sales_cents"]
        totals["net_rate"] = round(totals["net_cents"] / sales, 4) if sales else 0.0
        totals["commission_rate"] = round(
            totals["commission_cents"] / sales, 4) if sales else 0.0
        return {"rows": public_rows, "totals": totals,
                "currency": (rows[0].get("currency") if rows else "USD"),
                "preset": None, "total_buckets": len(public_rows)}
    if (metric == "agent_metrics" and isinstance(value, list)
            and (not value or (isinstance(value[0], Mapping)
                               and "agent_type" in value[0]))):
        return {"metrics": [{
            "agent_type": row.get("agent_type"), "status": row.get("status"),
            "runs": int(row.get("runs") or 0),
            "avg_duration_ms": round(float(row.get("avg_duration_ms") or 0), 2),
            "fallback_runs": int(row.get("fallback_runs") or 0),
        } for row in value if isinstance(row, Mapping)]}
    if (metric == "platform_overview" and isinstance(value, list)
            and (not value or (isinstance(value[0], Mapping)
                               and "tenants" in value[0]))):
        first = dict(value[0]) if value and isinstance(value[0], Mapping) else {}
        shop = first.get("shop_json") or {}
        if isinstance(shop, str):
            try:
                shop = json.loads(shop)
            except (TypeError, ValueError):
                shop = {}
        return {
            "tenants": int(first.get("tenants") or 0),
            "users": int(first.get("users") or 0),
            "disabled_users": int(first.get("disabled_users") or 0),
            "active_runs": int(first.get("active_runs") or 0),
            "total_runs": int(first.get("total_runs") or 0),
            "agent_active_runs": int(first.get("agent_active_runs") or 0),
            "agent_total_runs": int(first.get("agent_total_runs") or 0),
            "total_tokens": int(first.get("total_tokens") or 0),
            "paused_tenants": int(first.get("paused_tenants") or 0),
            "shop": shop if isinstance(shop, Mapping) else {},
        }
    if metric == "usage_summary":
        if isinstance(value, Mapping):
            return value
        if isinstance(value, list) and all(isinstance(row, Mapping) for row in value):
            if all("kind" in row and ("total" in row or "quantity" in row)
                   for row in value):
                return {
                    str(row["kind"]): int(row.get("total", row.get("quantity", 0)) or 0)
                    for row in value
                }
        raise DataAPIError(
            "usage_summary Registry result lacks the legacy {kind: total} contract")

    required = ENDPOINT_RESPONSE_KEYS.get(metric)
    if required is None:
        return value
    if not isinstance(value, Mapping):
        raise DataAPIError(
            f"{metric} Registry result must be a structured JSON object, got "
            f"{type(value).__name__}")
    missing = sorted(required.difference(value.keys()))
    if missing:
        raise DataAPIError(
            f"{metric} ADS/DWS adapter cannot preserve legacy response contract; "
            f"missing fields: {', '.join(missing)}")
    return value


@dataclass(frozen=True)
class MetricDefinition:
    """Data API 需要的最小指标契约。

    ``query`` 是由查询服务作者预先声明的 AnalyticsQuery；``executor`` 用于
    已经存在的复合聚合（如 analytics/overview），其签名同样只接收本模块
    注入的租户/环境/窗口参数。调用方不能把 SQL 片段传入这两个字段。
    """

    name: str
    version: int = 1
    query: service.AnalyticsQuery | None = None
    executor: Callable[..., Any] | None = None
    dimensions: tuple[str, ...] = ()
    status: str = "active"
    cache_ttl: int = 30
    # Registry metadata is retained on the adapter result so callers can
    # inspect the exact authority/version that produced a query.
    calc_sql: str = ""
    depends_on_tables: tuple[str, ...] = ()


class InMemoryMetricRegistry:
    """测试和迁移期 adapter。

    3I0 Registry 服务就绪后可通过 ``set_registry`` 注入一个有
    ``resolve(name)`` 方法的实现；这个 adapter 只保留 Data API 所需的兼容
    调用，不是第二份指标 Authority。
    """

    def __init__(self) -> None:
        self._metrics: dict[str, MetricDefinition] = {}
        self._lock = threading.RLock()

    def register(self, definition: MetricDefinition) -> None:
        if not isinstance(definition, MetricDefinition):
            raise TypeError("definition must be a MetricDefinition")
        with self._lock:
            self._metrics[definition.name] = definition

    def resolve(self, name: str, version: int | None = None) -> MetricDefinition | None:
        with self._lock:
            row = self._metrics.get(name)
            if row is not None and version is not None and row.version != version:
                return None
            return row


_SQL_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"


def _split_sql_list(value: str) -> tuple[str, ...]:
    """Split a Registry SELECT/GROUP list without accepting SQL fragments."""
    result: list[str] = []
    start = 0
    depth = 0
    for index, char in enumerate(value):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                raise MetricNotRegistered("unbalanced registered SQL expression")
        elif char == "," and depth == 0:
            result.append(value[start:index].strip())
            start = index + 1
    if depth:
        raise MetricNotRegistered("unbalanced registered SQL expression")
    result.append(value[start:].strip())
    return tuple(item for item in result if item)


def _compile_registered_query(spec: Any, version_row: Any | None = None) -> tuple[service.AnalyticsQuery, str, int]:
    """Compile the restricted MetricSpec SQL template to ``AnalyticsQuery``.

    The Registry stores SQL for audit/versioning, but DataAPI never executes it
    as raw SQL.  The compiler permits only SELECT/FROM, optional GROUP/ORDER,
    tenant/env placeholders, a ``dt BETWEEN :start_dt AND :end_dt`` window,
    and literal equality filters (for example ``event = 'cancel'``).  The
    tenant/env predicates are discarded and re-injected by ``run_query``.
    """
    import re

    sql = (getattr(version_row, "calc_sql", None) or spec.calc_sql or "").strip().rstrip(";")
    match = re.fullmatch(
        rf"\s*SELECT\s+(?P<select>.+?)\s+FROM\s+(?P<table>{_SQL_IDENTIFIER}(?:\.{_SQL_IDENTIFIER})?)"
        rf"(?:\s+WHERE\s+(?P<where>.*?))?"
        rf"(?:\s+GROUP\s+BY\s+(?P<group>.*?))?"
        rf"(?:\s+ORDER\s+BY\s+(?P<order>.*?))?\s*",
        sql, re.I | re.S)
    if match is None:
        raise MetricNotRegistered(
            f"metric has unsupported registered SQL template: {getattr(spec, 'name', '')}")

    select_columns = _split_sql_list(" ".join(match.group("select").split()))
    # Keep expressions controlled: aliases, identifiers, aggregate functions,
    # arithmetic and NULLIF are enough for current core metrics; comments,
    # subqueries and statement separators are rejected.
    # Function calls such as ``NULLIF(SUM(a), 0)`` legitimately contain
    # commas.  The list splitter above keeps those commas inside the
    # expression; allow them here while still rejecting operators, quoted
    # literals, comments, and arbitrary SQL.
    expression = re.compile(r"^[A-Za-z0-9_().,*+\-/\s]+(?:\s+AS\s+[A-Za-z_][A-Za-z0-9_]*)?$", re.I)
    if not select_columns or any(not expression.fullmatch(col) for col in select_columns):
        raise MetricNotRegistered("metric SELECT contains an unsupported expression")

    table = match.group("table").split(".")[-1]
    where = " ".join((match.group("where") or "").split())
    time_column = ""
    if where:
        window = re.compile(
            rf"(?P<column>{_SQL_IDENTIFIER})\s+BETWEEN\s+:start_dt\s+AND\s+:end_dt",
            re.I)
        window_match = window.search(where)
        if window_match:
            time_column = window_match.group("column")
            left = where[:window_match.start()].rstrip()
            right = where[window_match.end():].lstrip()
            if left.upper().endswith("AND"):
                left = left[:-3].rstrip()
            if right.upper().startswith("AND"):
                right = right[3:].lstrip()
            where = " AND ".join(part for part in (left, right) if part).strip()
        # Split only the remaining simple predicates.  No raw caller values
        # enter this path; literals are compile-time Registry metadata.
        predicates = [p.strip() for p in re.split(r"\s+AND\s+", where, flags=re.I) if p.strip()]
    else:
        predicates = []
    fixed: list[str] = []
    literal = re.compile(
        rf"(?P<column>{_SQL_IDENTIFIER})\s*(?P<op>=|!=)\s*'(?P<value>[A-Za-z0-9_.:-]+)'$",
        re.I)
    for predicate in predicates:
        if re.fullmatch(rf"tenant_id\s*=\s*:tenant_id", predicate, re.I):
            continue
        if re.fullmatch(rf"env\s*=\s*:env", predicate, re.I):
            continue
        found = literal.fullmatch(predicate)
        if found is None:
            raise MetricNotRegistered(
                f"metric WHERE predicate is outside the controlled template: {predicate!r}")
        fixed.append(f"{found.group('column')} {found.group('op')} '{found.group('value')}'")

    groups = tuple(item.strip() for item in _split_sql_list(match.group("group")) if item.strip()) if match.group("group") else ()
    if any(not re.fullmatch(_SQL_IDENTIFIER, item) for item in groups):
        raise MetricNotRegistered("metric GROUP BY contains an unsupported expression")
    order = ""
    if match.group("order"):
        order_parts = _split_sql_list(match.group("order"))
        if len(order_parts) != 1 or not re.fullmatch(rf"{_SQL_IDENTIFIER}(?:\s+(?:ASC|DESC))?", order_parts[0], re.I):
            raise MetricNotRegistered("metric ORDER BY contains an unsupported expression")
        order = " ".join(order_parts[0].split())
    query = service.AnalyticsQuery(
        table=table, select_columns=select_columns, group_by=groups,
        order_by=order, time_column=time_column,
        extra_where=" AND ".join(fixed))
    version = int(getattr(version_row, "version", None) or spec.current_version or 1)
    return query, sql, version


def _metric_definition_from_rows(spec: Any, version_row: Any | None = None) -> MetricDefinition:
    query, sql, version = _compile_registered_query(spec, version_row)
    return MetricDefinition(
        name=spec.name, version=version, query=query,
        dimensions=tuple(spec.dimensions or ()), status=spec.status,
        calc_sql=sql, depends_on_tables=tuple(spec.depends_on_tables or ()))


_SYNC_LOOP: asyncio.AbstractEventLoop | None = None
_SYNC_LOOP_THREAD: threading.Thread | None = None
_SYNC_LOOP_READY = threading.Event()
_SYNC_LOOP_LOCK = threading.Lock()


def _sync_loop_worker() -> None:
    """Own the event loop used by synchronous Registry resolution.

    The DB-backed Registry uses SQLAlchemy's asyncpg pool.  Creating a fresh
    loop for every synchronous ``DataAPI.query`` call leaves pooled
    connections attached to the closed loop and the next call fails with
    ``Future attached to a different loop``.  A single daemon loop gives that
    pool a stable owner while keeping the public Data API synchronous.
    """
    global _SYNC_LOOP
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    with _SYNC_LOOP_LOCK:
        _SYNC_LOOP = loop
        _SYNC_LOOP_READY.set()
    try:
        loop.run_forever()
    finally:  # pragma: no cover - process shutdown path
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def _run_coro_sync(factory: Callable[[], Any]) -> Any:
    """Run a DB coroutine from DataAPI's synchronous query surface.

    DataAPI intentionally remains sync because the Doris driver is sync.  The
    coroutine is submitted to one persistent daemon loop rather than a
    short-lived loop per call, so asyncpg/SQLAlchemy pooled connections are
    never reused across event loops.  This also works when the caller is
    already running inside a FastAPI event loop.
    """
    global _SYNC_LOOP_THREAD
    with _SYNC_LOOP_LOCK:
        if (_SYNC_LOOP_THREAD is None or not _SYNC_LOOP_THREAD.is_alive()
                or _SYNC_LOOP is None or _SYNC_LOOP.is_closed()):
            _SYNC_LOOP_READY.clear()
            _SYNC_LOOP_THREAD = threading.Thread(
                target=_sync_loop_worker,
                name="data-api-registry-loop",
                daemon=True,
            )
            _SYNC_LOOP_THREAD.start()
    _SYNC_LOOP_READY.wait()
    loop = _SYNC_LOOP
    if loop is None or loop.is_closed():  # pragma: no cover - startup race guard
        raise RuntimeError("Data API Registry event loop is unavailable")
    future = asyncio.run_coroutine_threadsafe(factory(), loop)
    return future.result()


class DatabaseMetricRegistry:
    """Sync/async adapter backed by ``metric_specs``/``metric_versions``.

    ``refresh(session)`` is the event-loop-safe path for tests and callers that
    already own an AsyncSession.  The default application adapter opens a
    fresh platform session per resolve, so a newly approved version becomes
    the default without a process restart.  No in-memory registration method
    is exposed: memory definitions remain an explicit test-only choice.
    """

    def __init__(self, *, session_factory: Callable[[], Any] | None = None,
                 session: Any | None = None) -> None:
        self._session_factory = session_factory
        self._session = session
        self._cache: dict[tuple[str, int | None], MetricDefinition] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _default_factory():
        """Open a session that is safe for the sync Data API boundary.

        ``query()`` is synchronous because the Doris driver is synchronous,
        so ``_run_coro_sync`` executes Registry resolution on a short-lived
        worker event loop.  Reusing the application's pooled asyncpg engine
        across those loops causes the second request to fail with a
        cross-loop Future error.  A per-call NullPool engine keeps the
        session loop-local and is disposed before the worker loop exits.
        """
        from sqlalchemy.ext.asyncio import (AsyncSession, async_sessionmaker,
                                             create_async_engine)
        from sqlalchemy.pool import NullPool
        from map_platform.config import settings

        @asynccontextmanager
        async def _opened():
            engine = create_async_engine(settings.DATABASE_URL,
                                         poolclass=NullPool)
            maker = async_sessionmaker(engine, class_=AsyncSession,
                                       expire_on_commit=False)
            try:
                async with maker() as session:
                    yield session
            finally:
                await engine.dispose()

        return _opened()

    async def _load(self, name: str, version: int | None = None,
                    session: Any | None = None) -> MetricDefinition | None:
        from agent.data.analytics.metrics.registry import canonical_metric_name
        from agent.governance import metric_repo

        db = session or self._session
        if db is not None:
            spec = await metric_repo.get_metric(db, canonical_metric_name(name),
                                                active_only=True)
            if spec is None:
                return None
            version_row = None
            if version is not None:
                version_row = await metric_repo.get_metric_version(
                    db, name=spec.name, version=version)
                if version_row is None:
                    return None
            return _metric_definition_from_rows(spec, version_row)

        factory = self._session_factory or self._default_factory
        async with factory() as opened:
            return await self._load(name, version=version, session=opened)

    async def refresh(self, session: Any | None = None) -> None:
        from agent.data.analytics.metrics.registry import canonical_metric_name
        from agent.governance import metric_repo

        db = session or self._session
        if db is None:
            factory = self._session_factory or self._default_factory
            async with factory() as opened:
                return await self.refresh(opened)
        rows = await metric_repo.list_metrics(db, active_only=True)
        loaded: dict[tuple[str, int | None], MetricDefinition] = {}
        for spec in rows:
            loaded[(canonical_metric_name(spec.name), None)] = \
                _metric_definition_from_rows(spec)
            for version in range(1, int(spec.current_version) + 1):
                version_row = await metric_repo.get_metric_version(
                    db, name=spec.name, version=version)
                if version_row is not None:
                    loaded[(canonical_metric_name(spec.name), version)] = \
                        _metric_definition_from_rows(spec, version_row)
        with self._lock:
            self._cache = loaded

    async def aresolve(self, name: str, version: int | None = None) -> MetricDefinition | None:
        key = (name, version)
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        row = await self._load(name, version=version)
        if row is not None:
            with self._lock:
                self._cache[key] = row
        return row

    def resolve(self, name: str, version: int | None = None) -> MetricDefinition | None:
        key = (name, version)
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        # A session-bound AsyncSession cannot safely cross the caller's event
        # loop; callers should await refresh() first.  The global/default
        # adapter has no bound session and can load synchronously in a worker.
        if self._session is not None:
            return None
        row = _run_coro_sync(lambda: self.aresolve(name, version=version))
        return row

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()


@dataclass
class _CacheEntry:
    expires_at: float
    value: Any


@dataclass
class _RateWindow:
    started_at: float
    calls: int = 0


@dataclass
class DataAPIStats:
    requests: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    rejected: int = 0
    slow_queries: int = 0
    total_latency_ms: float = 0.0

    def snapshot(self) -> dict[str, float | int]:
        requests = self.requests
        return {
            "requests": requests,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "rejected": self.rejected,
            "slow_queries": self.slow_queries,
            "cache_hit_rate": (self.cache_hits / requests if requests else 0.0),
            "avg_latency_ms": (self.total_latency_ms / requests
                               if requests else 0.0),
        }


class DataAPI:
    """统一、租户安全的分析取数服务。

    ``query`` 是同步方法，因为底层 pymysql Doris client 是同步驱动；现有
    ERP FastAPI 端点本来也通过 ``service.run_query`` 使用这个驱动。生产
    部署可在服务线程池中调用它，测试则可以直接 monkeypatch executor。
    """

    def __init__(self, *, registry: Any | None = None,
                 rate_limit: int = 60,
                 rate_window_seconds: int = 60,
                 slow_query_ms: int = 500) -> None:
        # Production default is the DB-backed Registry.  InMemoryMetricRegistry
        # is intentionally only selected when a test explicitly passes it.
        self.registry = registry if registry is not None else DatabaseMetricRegistry()
        self.rate_limit = max(1, int(rate_limit))
        self.rate_window_seconds = max(1, int(rate_window_seconds))
        self.slow_query_ms = max(1, int(slow_query_ms))
        self._cache: dict[str, _CacheEntry] = {}
        self._rate: dict[tuple[str, str], _RateWindow] = {}
        self._lock = threading.RLock()
        self.stats = DataAPIStats()

    def set_registry(self, registry: Any) -> None:
        if not hasattr(registry, "resolve"):
            raise TypeError("Metric Registry must expose resolve(name)")
        with self._lock:
            self.registry = registry
            self._cache.clear()

    def register_compat(self, definition: MetricDefinition) -> None:
        """仅供 3I0 adapter/测试注册，正式 Registry 注入后不再调用。"""
        register = getattr(self.registry, "register", None)
        if register is None:
            raise TypeError("configured Metric Registry is read-only")
        register(definition)

    def resolve(self, metric: str, *, version: int | None = None) -> MetricDefinition:
        if not metric or not isinstance(metric, str):
            raise MetricNotRegistered("metric name is required")
        try:
            definition = self.registry.resolve(metric, version=version)
        except TypeError:
            # Third-party/test adapters written against the original one-arg
            # interface remain valid; DB adapter supports version pinning.
            definition = self.registry.resolve(metric)
        if definition is None or getattr(definition, "status", "active") != "active":
            with self._lock:
                self.stats.rejected += 1
            raise MetricNotRegistered(f"metric is not registered: {metric}")
        return definition

    @staticmethod
    def _context(*, tenant_id: str, env: str) -> tuple[str, str]:
        # Do not permit an omitted env to silently become a cross-environment
        # query. ``service.run_query`` validates the allowed values too.
        if not tenant_id or not isinstance(tenant_id, str):
            raise TenantContextRequired("tenant_id is required")
        if env not in ("prod", "sim"):
            raise TenantContextRequired("env is required and must be prod or sim")
        return tenant_id, env

    def _allow(self, tenant_id: str, env: str, now: float) -> None:
        key = (tenant_id, env)
        with self._lock:
            window = self._rate.get(key)
            if window is None or now - window.started_at >= self.rate_window_seconds:
                self._rate[key] = _RateWindow(started_at=now, calls=1)
                return
            if window.calls >= self.rate_limit:
                self.stats.rejected += 1
                raise RateLimitExceeded(
                    f"Data API rate limit exceeded for tenant {tenant_id}")
            window.calls += 1

    @staticmethod
    def _cache_key(metric: str, definition: MetricDefinition, *,
                   tenant_id: str, env: str, since: datetime | None,
                   status_in: tuple[str, ...] | None, limit: int,
                   dimensions: Mapping[str, Any] | None) -> str:
        # repr is deterministic for sorted tuples and avoids putting arbitrary
        # caller SQL into a key. Values are inputs, not executable expressions.
        dim_key = tuple(sorted((str(k), repr(v)) for k, v in (dimensions or {}).items()
                               if not str(k).startswith("_")))
        return repr((metric, definition.version, tenant_id, env,
                     since.isoformat() if since else None,
                     tuple(status_in or ()), int(limit), dim_key))

    def _execute(self, metric: str, definition: MetricDefinition, *,
                 tenant_id: str, env: str, since: datetime | None,
                 status_in: tuple[str, ...] | None, limit: int,
                 dimensions: Mapping[str, Any] | None) -> Any:
        if definition.executor is not None:
            return definition.executor(tenant_id=tenant_id, env=env,
                                       since=since, status_in=status_in,
                                       limit=limit,
                                       dimensions=dimensions or {})
        if definition.query is not None:
            return service.run_query(definition.query,
                                     tenant_id=tenant_id, env=env,
                                     since=since, status_in=status_in,
                                     limit=limit)
        raise MetricNotRegistered(
            f"metric has no executable definition: {metric}")

    def query(self, metric: str, *, tenant_id: str, env: str,
              since: datetime | None = None,
              status_in: tuple[str, ...] | None = None,
              limit: int = 1000,
              dimensions: Mapping[str, Any] | None = None,
              version: int | None = None) -> Any:
        """按 Registry 指标取数；租户、环境缺一不可。"""
        tenant_id, env = self._context(tenant_id=tenant_id, env=env)
        definition = self.resolve(metric, version=version)
        if not isinstance(limit, int) or limit < 1 or limit > 100_000:
            raise ValueError("limit must be between 1 and 100000")
        now = time.monotonic()
        self._allow(tenant_id, env, now)
        key = self._cache_key(metric, definition, tenant_id=tenant_id,
                              env=env, since=since, status_in=status_in,
                              limit=limit, dimensions=dimensions)
        ttl = max(0, int(definition.cache_ttl))
        with self._lock:
            self.stats.requests += 1
            entry = self._cache.get(key)
            if entry is not None and (ttl == 0 or entry.expires_at > now):
                self.stats.cache_hits += 1
                return entry.value
            self.stats.cache_misses += 1
            if entry is not None:
                self._cache.pop(key, None)
        started = time.perf_counter()
        try:
            result = self._execute(metric, definition, tenant_id=tenant_id,
                                   env=env, since=since, status_in=status_in,
                                   limit=limit, dimensions=dimensions)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            with self._lock:
                self.stats.total_latency_ms += elapsed_ms
                if elapsed_ms > self.slow_query_ms:
                    self.stats.slow_queries += 1
            if elapsed_ms > self.slow_query_ms:
                log.warning("slow Data API query metric=%s tenant=%s env=%s latency_ms=%.1f",
                            metric, tenant_id, env, elapsed_ms)
        with self._lock:
            if ttl > 0:
                self._cache[key] = _CacheEntry(expires_at=now + ttl,
                                               value=result)
        return result

    async def aquery(self, metric: str, *, tenant_id: str, env: str,
                     since: datetime | None = None,
                     status_in: tuple[str, ...] | None = None,
                     limit: int = 1000,
                     dimensions: Mapping[str, Any] | None = None,
                     version: int | None = None) -> Any:
        """Async counterpart for callers that already own an AsyncSession.

        The Doris executor remains synchronous; only Registry resolution is
        awaited.  This is also the event-loop-safe integration path for a
        ``DatabaseMetricRegistry(session=...)`` in tests.
        """
        tenant_id, env = self._context(tenant_id=tenant_id, env=env)
        resolver = getattr(self.registry, "aresolve", None)
        if resolver is None:
            definition = self.resolve(metric, version=version)
        else:
            definition = await resolver(metric, version=version)
            if definition is None or getattr(definition, "status", "active") != "active":
                with self._lock:
                    self.stats.rejected += 1
                raise MetricNotRegistered(f"metric is not registered: {metric}")
        # Keep async behavior consistent with query's security/limit checks;
        # this method deliberately does not duplicate cache logic because the
        # sync path is the production Doris boundary.
        if not isinstance(limit, int) or limit < 1 or limit > 100_000:
            raise ValueError("limit must be between 1 and 100000")
        return self._execute(metric, definition, tenant_id=tenant_id, env=env,
                             since=since, status_in=status_in, limit=limit,
                             dimensions=dimensions)

    async def query_async(self, metric: str, *, tenant_id: str, env: str,
                          since: datetime | None = None,
                          status_in: tuple[str, ...] | None = None,
                          limit: int = 1000,
                          dimensions: Mapping[str, Any] | None = None,
                          executor_override: Callable[..., Any] | None = None) -> Any:
        """Async counterpart used by endpoints whose source adapter is async.

        ``executor_override`` is an implementation adapter only; the metric
        name is still resolved from Registry and security/cache/rate-limit are
        applied here. It is intentionally not exposed by HTTP routes.
        """
        tenant_id, env = self._context(tenant_id=tenant_id, env=env)
        definition = self.resolve(metric)
        if not isinstance(limit, int) or limit < 1 or limit > 100_000:
            raise ValueError("limit must be between 1 and 100000")
        now = time.monotonic()
        self._allow(tenant_id, env, now)
        key = self._cache_key(metric, definition, tenant_id=tenant_id,
                              env=env, since=since, status_in=status_in,
                              limit=limit, dimensions=dimensions)
        ttl = max(0, int(definition.cache_ttl))
        with self._lock:
            self.stats.requests += 1
            entry = self._cache.get(key)
            if entry is not None and (ttl == 0 or entry.expires_at > now):
                self.stats.cache_hits += 1
                return entry.value
            self.stats.cache_misses += 1
            if entry is not None:
                self._cache.pop(key, None)
        started = time.perf_counter()
        try:
            fn = executor_override or definition.executor
            if fn is None and definition.query is not None:
                return await asyncio.to_thread(
                    self.query, metric, tenant_id=tenant_id, env=env,
                    since=since, status_in=status_in, limit=limit,
                    dimensions=dimensions)
            if fn is None:
                raise MetricNotRegistered(f"metric has no executable definition: {metric}")
            result = fn(tenant_id=tenant_id, env=env, since=since,
                        status_in=status_in, limit=limit,
                        dimensions=dimensions or {})
            if inspect.isawaitable(result):
                result = await result
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            with self._lock:
                self.stats.total_latency_ms += elapsed_ms
                if elapsed_ms > self.slow_query_ms:
                    self.stats.slow_queries += 1
            if elapsed_ms > self.slow_query_ms:
                log.warning("slow Data API query metric=%s tenant=%s env=%s latency_ms=%.1f",
                            metric, tenant_id, env, elapsed_ms)
        with self._lock:
            if ttl > 0:
                self._cache[key] = _CacheEntry(expires_at=now + ttl,
                                               value=result)
        return result

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def metrics(self) -> dict[str, float | int]:
        with self._lock:
            return self.stats.snapshot()


def _register_builtin_metrics(api: DataAPI) -> None:
    """迁移期把已有 3A 查询登记为 Registry 兼容视图。

    这不是新口径：查询定义仍来自 ``app.analytics.service`` 的常量。3I0
    service 注入真实 Registry 后，这些兼容注册会被替换/忽略。
    """
    # executor 通过属性查找调用 service 函数，而不是在初始化时捕获函数
    # 对象。这样迁移期的降级测试/运行时开关仍能 monkeypatch 原有 service
    # 入口，且 Data API 不会绕过既有观测与错误处理。
    api.register_compat(MetricDefinition(
        name="sales_trend", query=service.STATS_TREND_DAILY,
        dimensions=("tenant", "env", "day"),
        executor=lambda *, tenant_id, since, status_in, limit, **_: service.stats_trend_daily(
            tenant_id, since=since, status_in=status_in or (), limit=limit)))
    api.register_compat(MetricDefinition(
        name="sales_by_product", query=service.STATS_OVERVIEW_PRODUCT_SALES,
        dimensions=("tenant", "env", "product"),
        executor=lambda *, tenant_id, since, status_in, limit, **_: service.stats_overview_product_sales(
            tenant_id, since=since, status_in=status_in or (), limit=limit)))
    api.register_compat(MetricDefinition(
        name="analytics_erp_page_views", query=service.ERP_PAGE_VIEWS,
        dimensions=("tenant", "env", "day")))
    api.register_compat(MetricDefinition(
        name="analytics_overview_erp",
        dimensions=("tenant", "env", "day"),
        executor=lambda *, tenant_id, since, **_: service.analytics_overview_erp(
            tenant_id, since=since)))
    api.register_compat(MetricDefinition(
        name="analytics_overview_buyer",
        dimensions=("tenant", "env", "day"),
        executor=lambda *, tenant_id, since, **_: service.analytics_overview_buyer(
            tenant_id, since=since)))
    # 3I3 endpoint keys are backed by ADS/DWS structured queries.  The response
    # shapers may evolve independently, but no request-serving endpoint needs
    # to own a second SQL/PG aggregation definition.
    dws_daily = service.AnalyticsQuery(
        table="ads_daily_operations",
        select_columns=("dt", "SUM(gmv_cents) AS gmv_cents",
                        "SUM(gross_margin_cents) AS gross_margin_cents",
                        "SUM(refunded_cents) AS refunded_cents",
                        "SUM(order_count) AS order_count",
                        "SUM(cost_cents) AS cost_cents"),
        group_by=("dt",), order_by="dt DESC")
    for name in ("commerce_overview", "crm_overview", "settlement_report",
                 "agent_metrics", "platform_overview", "usage_summary"):
        api.register_compat(MetricDefinition(name=name, query=dws_daily,
                                              dimensions=("tenant", "env", "day")))


data_api = DataAPI()


__all__ = [
    "DataAPI", "DataAPIError", "DataAPIStats", "DatabaseMetricRegistry",
    "InMemoryMetricRegistry",
    "MetricDefinition", "MetricNotRegistered", "RateLimitExceeded",
    "TenantContextRequired", "data_api",
]
