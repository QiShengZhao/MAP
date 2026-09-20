"""T15 safe, deduplicated commerce exception signals.

This module is an internal adapter, not an external monitoring integration.
Callers provide stable request/correlation identifiers and, when available,
tenant and merchant identifiers. The adapter deliberately accepts no free
form exception, request, payment, or provider payload.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
from collections import Counter, OrderedDict
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable, Mapping, Protocol

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy import select

from thor_platform.db import tenant_session_for
from thor_platform.db_bindings import CATALOG, ERP, ORDER
from thor.platform.infra.trace import get_trace_id, new_trace_id
from thor_platform.observability.t15_signal_outbox import T15SignalOutbox


T15_SIGNAL_SCHEMA = "shop.t15.exception.v1"
T15_METRIC_NAME = "shop_t15_exception_total"
T15_AUDIT_WRITE_FAILURE_METRIC = "shop_t15_audit_write_failure_total"
T15_DEDUPE_MAX_ENTRIES = 10_000
T15_DEDUPE_TTL_SECONDS = 300.0
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")

SIGNAL_KINDS: Mapping[str, tuple[str, str]] = {
    "search_error": ("search", "search_error"),
    "shipping_quote_failure": ("shipping_quote", "shipping_quote_failed"),
    "tax_quote_failure": ("tax_quote", "tax_quote_failed"),
    "storefront_publish_failure": (
        "storefront_publish", "storefront_publish_failed"),
    "storefront_publish_conflict": (
        "storefront_publish", "storefront_publish_conflict"),
    "payment_status_unknown": ("payment_status", "payment_status_unknown"),
}


class T15SignalError(ValueError):
    """Raised when a caller asks for an undefined T15 signal kind."""


class CounterSink(Protocol):
    def increment(self, name: str, *, tags: Mapping[str, str]) -> None:
        """Increment one internal counter with low-cardinality tags."""


AuditWriter = Callable[[dict[str, Any]], None]


def make_erp_audit_writer(record_audit: Callable[..., None], db: Any,
                          auth: Any) -> AuditWriter:
    """Adapt the existing ERP ``record_audit`` function."""
    def _write(event: dict[str, Any]) -> None:
        record_audit(
            db, auth, action=f"t15.exception.{event['error_code']}",
            entity_type="observability", entity_id=event["dedupe_digest"],
            metadata=event)
    return _write


def _safe_id(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text if _SAFE_ID.fullmatch(text) else ""


def _safe_tenant_id(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text if _SAFE_TENANT_ID.fullmatch(text) else ""


class InProcessCounterSink:
    """Internal counter sink with no network or vendor dependency."""

    def __init__(self) -> None:
        self._counts: Counter[tuple[str, tuple[tuple[str, str], ...]]] = Counter()
        self._lock = RLock()

    def increment(self, name: str, *, tags: Mapping[str, str]) -> None:
        key = (name, tuple(sorted((str(k), str(v)) for k, v in tags.items())))
        with self._lock:
            self._counts[key] += 1

    def snapshot(self) -> dict[tuple[str, tuple[tuple[str, str], ...]], int]:
        with self._lock:
            return dict(self._counts)


class _BoundedTTLDedupeCache:
    """Thread-safe, bounded FIFO/TTL claim cache for one process.

    The monotonic clock is injected so expiry can be tested without sleeping.
    Entries have the same TTL, so insertion order is also expiry order. A
    claim and its capacity eviction are one locked operation, which makes
    concurrent callers for one key deterministic. This is intentionally only
    process-local noise reduction, not a cross-worker exactly-once primitive.
    """

    def __init__(self, *, max_entries: int, ttl_seconds: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if isinstance(max_entries, bool) or max_entries < 1:
            raise ValueError("dedupe max_entries must be at least 1")
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("dedupe ttl_seconds must be finite and positive")
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, float] = OrderedDict()
        self._lock = RLock()

    def claim(self, digest: str) -> bool:
        """Return whether ``digest`` is new and reserve it if so."""
        now = self._clock()
        with self._lock:
            self._purge_expired_locked(now)
            if digest in self._entries:
                return False
            if len(self._entries) >= self.max_entries:
                self._entries.popitem(last=False)
            self._entries[digest] = now + self.ttl_seconds
            return True

    def purge_expired(self) -> int:
        """Remove expired entries and return the number removed."""
        with self._lock:
            before = len(self._entries)
            self._purge_expired_locked(self._clock())
            return before - len(self._entries)

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def _purge_expired_locked(self, now: float) -> None:
        while self._entries:
            _, expires_at = next(iter(self._entries.items()))
            if expires_at > now:
                break
            self._entries.popitem(last=False)


def _configured_dedupe_value(name: str, default: int | float,
                             converter: Callable[[str], int | float]) -> int | float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = converter(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class T15ExceptionSignal:
    """Allowlisted event shared by logs, metrics and the audit adapter."""

    kind: str
    operation: str
    error_code: str
    request_id: str
    correlation_id: str
    tenant_id: str = ""
    merchant_id: str = ""
    market: str = ""
    dedupe_digest: str = ""

    def as_dict(self) -> dict[str, Any]:
        event: dict[str, Any] = {
            "schema": T15_SIGNAL_SCHEMA,
            "kind": self.kind,
            "operation": self.operation,
            "error_code": self.error_code,
            "request_id": self.request_id,
            "correlation_id": self.correlation_id,
            "dedupe_digest": self.dedupe_digest,
        }
        if self.tenant_id:
            event["tenant_id"] = self.tenant_id
        if self.merchant_id:
            event["merchant_id"] = self.merchant_id
        if self.market:
            event["market"] = self.market
        return event


@dataclass(frozen=True)
class T15Emission:
    signal: T15ExceptionSignal
    duplicate: bool
    persistent: bool = False
    persistence_state: str = "non_persistent_degraded"


class T15ExceptionEmitter:
    """Emit one safe T15 signal at most once per stable event key."""

    def __init__(self, *, logger: logging.Logger | None = None,
                 counters: CounterSink | None = None,
                 audit_writer: AuditWriter | None = None,
                 dedupe_max_entries: int | None = None,
                 dedupe_ttl_seconds: float | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 _dedupe_cache: _BoundedTTLDedupeCache | None = None) -> None:
        self.logger = logger or logging.getLogger("shop.t15.exceptions")
        self.counters = counters or InProcessCounterSink()
        self.audit_writer = audit_writer
        if _dedupe_cache is None:
            configured_max = _configured_dedupe_value(
                "T15_DEDUPE_MAX_ENTRIES", T15_DEDUPE_MAX_ENTRIES, int)
            configured_ttl = _configured_dedupe_value(
                "T15_DEDUPE_TTL_SECONDS", T15_DEDUPE_TTL_SECONDS, float)
            _dedupe_cache = _BoundedTTLDedupeCache(
                max_entries=dedupe_max_entries if dedupe_max_entries is not None
                else int(configured_max),
                ttl_seconds=dedupe_ttl_seconds if dedupe_ttl_seconds is not None
                else float(configured_ttl),
                clock=clock)
        self._dedupe_cache = _dedupe_cache

    def with_audit_writer(self, audit_writer: AuditWriter) -> T15ExceptionEmitter:
        """Create a request-scoped view without resetting global dedupe state."""
        return T15ExceptionEmitter(
            logger=self.logger, counters=self.counters,
            audit_writer=audit_writer, _dedupe_cache=self._dedupe_cache)

    @property
    def dedupe_cache_size(self) -> int:
        return self._dedupe_cache.size

    def purge_expired_dedupe(self) -> int:
        """Explicitly clean expired process-local dedupe entries."""
        return self._dedupe_cache.purge_expired()

    def emit(self, kind: str, *, request_id: str = "",
             correlation_id: str = "", tenant_id: str = "",
             merchant_id: str = "", market: str = "",
             dedupe_key: str = "") -> T15Emission:
        try:
            operation, error_code = SIGNAL_KINDS[kind]
        except KeyError as exc:
            raise T15SignalError(f"unknown T15 signal kind: {kind!r}") from exc

        safe_request_id = _safe_id(request_id) or _safe_id(get_trace_id())
        safe_request_id = safe_request_id or new_trace_id()
        safe_correlation_id = _safe_id(correlation_id) or safe_request_id
        safe_tenant_id = _safe_tenant_id(tenant_id)
        safe_merchant_id = _safe_id(merchant_id)
        safe_market = _safe_id(market)
        stable_key = dedupe_key.strip() if dedupe_key.strip() else (
            f"{safe_request_id}:{kind}")
        dedupe_digest = hashlib.sha256(stable_key.encode("utf-8")).hexdigest()
        signal = T15ExceptionSignal(
            kind=kind, operation=operation, error_code=error_code,
            request_id=safe_request_id, correlation_id=safe_correlation_id,
            tenant_id=safe_tenant_id, merchant_id=safe_merchant_id,
            market=safe_market,
            dedupe_digest=dedupe_digest)

        if not self._dedupe_cache.claim(dedupe_digest):
            return T15Emission(signal=signal, duplicate=True)
        event = signal.as_dict()
        self._log_event(event, persistence="non_persistent_degraded")
        self.counters.increment(
            T15_METRIC_NAME,
            tags={"operation": operation, "error_code": error_code})
        if self.audit_writer is not None:
            try:
                self.audit_writer(dict(event))
            except Exception:  # noqa: BLE001 - observability must degrade visibly
                self.logger.error(
                    "t15 audit persistence degraded schema=%s operation=%s "
                    "error_code=%s request_id=%s dedupe_digest=%s",
                    T15_SIGNAL_SCHEMA, operation, error_code,
                    safe_request_id, dedupe_digest)
                self.counters.increment(
                    T15_AUDIT_WRITE_FAILURE_METRIC,
                    tags={"operation": operation, "error_code": error_code})
        return T15Emission(signal=signal, duplicate=False)

    def _log_event(self, event: dict[str, Any], *, persistence: str) -> None:
        log_event = dict(event)
        log_event["persistence"] = persistence
        log_event["durable_dedupe"] = persistence == "database_outbox"
        self.logger.error("%s", json.dumps(log_event, sort_keys=True,
                                            separators=(",", ":")))


def _build_signal(kind: str, *, request_id: str = "",
                  correlation_id: str = "", tenant_id: str = "",
                  merchant_id: str = "", market: str = "",
                  dedupe_key: str = "") -> tuple[T15ExceptionSignal, str]:
    try:
        operation, error_code = SIGNAL_KINDS[kind]
    except KeyError as exc:
        raise T15SignalError(f"unknown T15 signal kind: {kind!r}") from exc

    safe_request_id = _safe_id(request_id) or _safe_id(get_trace_id())
    safe_request_id = safe_request_id or new_trace_id()
    safe_correlation_id = _safe_id(correlation_id) or safe_request_id
    safe_tenant_id = _safe_tenant_id(tenant_id)
    safe_merchant_id = _safe_id(merchant_id)
    safe_market = _safe_id(market)
    stable_key = dedupe_key.strip() if dedupe_key.strip() else (
        f"{safe_request_id}:{kind}")
    dedupe_digest = hashlib.sha256(stable_key.encode("utf-8")).hexdigest()
    # Keep a bounded display value, but never use it for uniqueness.
    event_key = stable_key if len(stable_key) <= 255 else (
        f"{stable_key[:190]}:{dedupe_digest}")
    return T15ExceptionSignal(
        kind=kind, operation=operation, error_code=error_code,
        request_id=safe_request_id, correlation_id=safe_correlation_id,
        tenant_id=safe_tenant_id, merchant_id=safe_merchant_id,
        market=safe_market, dedupe_digest=dedupe_digest), event_key


async def emit_persisted_t15_exception(
        db: Any, kind: str, *, request_id: str = "", correlation_id: str = "",
        tenant_id: str = "", merchant_id: str = "", market: str = "",
        dedupe_key: str = "", audit_writer: AuditWriter | None = None,
        audit_writer_factory: Callable[[Any], AuditWriter] | None = None,
        emitter: T15ExceptionEmitter | None = None,
        source_db: str | None = None,
        trusted_tenant_id: str | None = None) -> T15Emission:
    """Insert one T15 receipt/outbox row in an owner-controlled transaction.

    Catalog and Order callers identify their source domain and trusted tenant
    claim. Those calls use a dedicated ERP tenant session, so their business
    session is never committed or rolled back by this observability writer.
    A direct ``db`` is retained only for isolated tests that omit ``source_db``.
    """
    active = emitter or _request_t15_emitter.get() or default_t15_emitter
    signal, event_key = _build_signal(
        kind, request_id=request_id, correlation_id=correlation_id,
        tenant_id=tenant_id, merchant_id=merchant_id, market=market,
        dedupe_key=dedupe_key)
    safe_claim = _safe_tenant_id(trusted_tenant_id)
    if source_db in {CATALOG, ORDER, ERP}:
        if not safe_claim or safe_claim != signal.tenant_id:
            active._log_event(signal.as_dict(), persistence="non_persistent_degraded")
            active.counters.increment(
                T15_AUDIT_WRITE_FAILURE_METRIC,
                tags={"operation": signal.operation, "error_code": signal.error_code})
            return T15Emission(signal=signal, duplicate=False, persistent=False)
        owner_context = tenant_session_for(ERP, safe_claim)
    elif db is not None and hasattr(db, "execute"):
        @asynccontextmanager
        async def _legacy_owner_context():
            yield db
        owner_context = _legacy_owner_context()
    else:
        return active.emit(kind, request_id=signal.request_id,
                           correlation_id=signal.correlation_id,
                           tenant_id=signal.tenant_id,
                           merchant_id=signal.merchant_id, market=signal.market,
                           dedupe_key=event_key)

    event = signal.as_dict()
    if not signal.tenant_id:
        active._log_event(event, persistence="non_persistent_degraded")
        active.counters.increment(
            T15_AUDIT_WRITE_FAILURE_METRIC,
            tags={"operation": signal.operation, "error_code": signal.error_code})
        return T15Emission(signal=signal, duplicate=False, persistent=False)
    values = {
        "tenant_id": signal.tenant_id,
        "signal_kind": signal.kind,
        "operation": signal.operation,
        "event_key": event_key,
        "event_digest": signal.dedupe_digest,
        "error_code": signal.error_code,
        "payload": event,
        "request_id": signal.request_id,
        "correlation_id": signal.correlation_id,
        "dispatch_state": "pending",
    }
    table = T15SignalOutbox.__table__
    try:
        async with owner_context as owner_db:
            owner_dialect = getattr(getattr(owner_db, "bind", None), "dialect", None)
            owner_name = getattr(owner_dialect, "name", "")
            if owner_name == "postgresql":
                statement = pg_insert(table).values(**values).on_conflict_do_nothing(
                    index_elements=["tenant_id", "signal_kind", "event_digest"])
            elif owner_name == "sqlite":
                statement = sqlite_insert(table).values(**values).on_conflict_do_nothing(
                    index_elements=["tenant_id", "signal_kind", "event_digest"])
            else:
                raise RuntimeError("unsupported ERP owner database dialect")
            try:
                result = await owner_db.execute(statement)
            except Exception:
                active._log_event(event, persistence="write_failed")
                active.counters.increment(
                    T15_AUDIT_WRITE_FAILURE_METRIC,
                    tags={"operation": signal.operation,
                          "error_code": signal.error_code})
                return T15Emission(signal=signal, duplicate=False,
                                    persistence_state="write_failed")
            inserted = result.rowcount == 1
            if not inserted:
                return T15Emission(signal=signal, duplicate=True, persistent=True,
                                    persistence_state="persisted")
            writer = (audit_writer_factory(owner_db) if audit_writer_factory
                       else audit_writer or active.audit_writer)
            if writer is not None:
                try:
                    writer(dict(event))
                except Exception:  # noqa: BLE001 - audit degradation is observable
                    active.logger.error(
                        "t15 audit persistence degraded schema=%s operation=%s "
                        "error_code=%s request_id=%s dedupe_digest=%s",
                        T15_SIGNAL_SCHEMA, signal.operation, signal.error_code,
                        signal.request_id, signal.dedupe_digest)
                    active.counters.increment(
                        T15_AUDIT_WRITE_FAILURE_METRIC,
                        tags={"operation": signal.operation,
                              "error_code": signal.error_code})
            try:
                await owner_db.commit()
            except Exception:
                # COMMIT may have reached the database before the client saw
                # the error. Roll back only this dedicated owner session, then
                # query the receipt to distinguish persisted from unknown.
                try:
                    await owner_db.rollback()
                    found = await owner_db.scalar(select(T15SignalOutbox.id).where(
                        T15SignalOutbox.tenant_id == signal.tenant_id,
                        T15SignalOutbox.signal_kind == signal.kind,
                        T15SignalOutbox.event_digest == signal.dedupe_digest))
                except Exception:
                    found = None
                if found:
                    active._log_event(event, persistence="database_outbox")
                    return T15Emission(signal=signal, duplicate=False,
                                       persistent=True,
                                       persistence_state="persisted")
                active._log_event(event, persistence="commit_unknown")
                active.counters.increment(
                    T15_AUDIT_WRITE_FAILURE_METRIC,
                    tags={"operation": signal.operation,
                          "error_code": signal.error_code})
                return T15Emission(signal=signal, duplicate=False,
                                   persistence_state="commit_unknown")
    except Exception:  # noqa: BLE001 - never claim durable on DB failure
        active._log_event(event, persistence="write_failed")
        active.counters.increment(
            T15_AUDIT_WRITE_FAILURE_METRIC,
            tags={"operation": signal.operation, "error_code": signal.error_code})
        return T15Emission(signal=signal, duplicate=False, persistent=False,
                           persistence_state="write_failed")

    active._log_event(event, persistence="database_outbox")
    active.counters.increment(
        T15_METRIC_NAME,
        tags={"operation": signal.operation, "error_code": signal.error_code})
    return T15Emission(signal=signal, duplicate=False, persistent=True,
                       persistence_state="persisted")


default_t15_emitter = T15ExceptionEmitter()
_request_t15_emitter: ContextVar[T15ExceptionEmitter | None] = ContextVar(
    "request_t15_emitter", default=None)


@contextmanager
def t15_emitter_scope(emitter: T15ExceptionEmitter):
    """Bind one emitter to the current request/task and always restore it."""
    token = _request_t15_emitter.set(emitter)
    try:
        yield emitter
    finally:
        _request_t15_emitter.reset(token)


def emit_t15_exception(kind: str, **kwargs: object) -> T15Emission:
    emitter = _request_t15_emitter.get() or default_t15_emitter
    return emitter.emit(kind, **kwargs)


def emit_search_error(**kwargs: object) -> T15Emission:
    return emit_t15_exception("search_error", **kwargs)


def emit_shipping_quote_failure(**kwargs: object) -> T15Emission:
    return emit_t15_exception("shipping_quote_failure", **kwargs)


def emit_tax_quote_failure(**kwargs: object) -> T15Emission:
    return emit_t15_exception("tax_quote_failure", **kwargs)


def emit_storefront_publish_failure(**kwargs: object) -> T15Emission:
    return emit_t15_exception("storefront_publish_failure", **kwargs)


def emit_storefront_publish_conflict(**kwargs: object) -> T15Emission:
    return emit_t15_exception("storefront_publish_conflict", **kwargs)


def emit_payment_status_unknown(**kwargs: object) -> T15Emission:
    return emit_t15_exception("payment_status_unknown", **kwargs)
