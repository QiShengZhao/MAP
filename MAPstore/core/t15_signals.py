"""Commerce-owned safe, deduplicated T15 exception signals."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable, Mapping

from MAPstore.backend.domain.t15_signal_outbox import T15SignalOutbox
from MAPstore.core.database import tenant_session_for
from MAPstore.core.db_bindings import CATALOG, ERP, ORDER

T15_SIGNAL_SCHEMA = "shop.t15.exception.v1"
T15_METRIC_NAME = "shop_t15_exception_total"
T15_AUDIT_WRITE_FAILURE_METRIC = "shop_t15_audit_write_failure_total"
SIGNAL_KINDS = {
    "search_error": ("search", "search_error"),
    "shipping_quote_failure": ("shipping_quote", "shipping_quote_failed"),
    "tax_quote_failure": ("tax_quote", "tax_quote_failed"),
    "storefront_publish_failure": ("storefront_publish", "storefront_publish_failed"),
    "storefront_publish_conflict": ("storefront_publish", "storefront_publish_conflict"),
    "payment_status_unknown": ("payment_status", "payment_status_unknown"),
}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")


class T15SignalError(ValueError):
    pass


@dataclass(frozen=True)
class T15ExceptionSignal:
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
        value = {"schema": T15_SIGNAL_SCHEMA, "kind": self.kind,
                 "operation": self.operation, "error_code": self.error_code,
                 "request_id": self.request_id,
                 "correlation_id": self.correlation_id,
                 "dedupe_digest": self.dedupe_digest}
        for key in ("tenant_id", "merchant_id", "market"):
            item = getattr(self, key)
            if item:
                value[key] = item
        return value


@dataclass(frozen=True)
class T15Emission:
    signal: T15ExceptionSignal
    duplicate: bool
    persistent: bool = False
    persistence_state: str = "non_persistent_degraded"


class InProcessCounterSink:
    def __init__(self) -> None:
        self.counts: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}
        self._lock = RLock()

    def increment(self, name: str, *, tags: Mapping[str, str]) -> None:
        key = (name, tuple(sorted(tags.items())))
        with self._lock:
            self.counts[key] = self.counts.get(key, 0) + 1


class T15ExceptionEmitter:
    def __init__(self, *, logger=None, counters=None, audit_writer=None,
                 dedupe_max_entries=10_000, dedupe_ttl_seconds=300.0,
                 clock=time.monotonic, _cache=None):
        if dedupe_max_entries < 1 or dedupe_ttl_seconds <= 0:
            raise ValueError("dedupe limits must be positive")
        self.logger = logger or logging.getLogger("shop.t15.exceptions")
        self.counters = counters or InProcessCounterSink()
        self.audit_writer = audit_writer
        self._clock, self._capacity, self._ttl = clock, dedupe_max_entries, dedupe_ttl_seconds
        self._cache = _cache if _cache is not None else OrderedDict()
        self._lock = RLock()

    def with_audit_writer(self, writer):
        return T15ExceptionEmitter(logger=self.logger, counters=self.counters,
                                   audit_writer=writer, _cache=self._cache)

    def emit(self, kind: str, *, request_id="", correlation_id="", tenant_id="",
             merchant_id="", market="", dedupe_key="") -> T15Emission:
        if kind not in SIGNAL_KINDS:
            raise T15SignalError(f"unknown T15 signal kind: {kind!r}")
        operation, code = SIGNAL_KINDS[kind]
        safe = lambda v, pattern: str(v or "").strip() if pattern.fullmatch(str(v or "").strip()) else ""
        rid = safe(request_id, _SAFE_ID) or f"t15-{time.time_ns()}"
        cid = safe(correlation_id, _SAFE_ID) or rid
        tid = safe(tenant_id, _SAFE_TENANT)
        mid, mkt = safe(merchant_id, _SAFE_ID), safe(market, _SAFE_ID)
        stable = str(dedupe_key).strip() or f"{rid}:{kind}"
        digest = hashlib.sha256(stable.encode()).hexdigest()
        signal = T15ExceptionSignal(kind, operation, code, rid, cid, tid, mid, mkt, digest)
        now = self._clock()
        with self._lock:
            while self._cache and next(iter(self._cache.values())) <= now:
                self._cache.popitem(last=False)
            if digest in self._cache:
                return T15Emission(signal, True)
            while len(self._cache) >= self._capacity:
                self._cache.popitem(last=False)
            self._cache[digest] = now + self._ttl
        event = signal.as_dict()
        self.logger.error("%s", json.dumps(event, sort_keys=True, separators=(",", ":")))
        self.counters.increment(T15_METRIC_NAME, tags={"operation": operation, "error_code": code})
        if self.audit_writer:
            try:
                self.audit_writer(dict(event))
            except Exception:
                self.counters.increment(T15_AUDIT_WRITE_FAILURE_METRIC,
                                        tags={"operation": operation, "error_code": code})
        return T15Emission(signal, False)


default_t15_emitter = T15ExceptionEmitter()
_request_emitter: ContextVar[T15ExceptionEmitter | None] = ContextVar("commerce_t15_emitter", default=None)


class t15_emitter_scope:
    def __init__(self, emitter):
        self.emitter = emitter

    def __enter__(self):
        self.token = _request_emitter.set(self.emitter)
        return self.emitter

    def __exit__(self, *_):
        _request_emitter.reset(self.token)


def emit_t15_exception(kind, **kwargs):
    return (_request_emitter.get() or default_t15_emitter).emit(kind, **kwargs)


def emit_storefront_publish_failure(**kwargs):
    return emit_t15_exception("storefront_publish_failure", **kwargs)


def emit_storefront_publish_conflict(**kwargs):
    return emit_t15_exception("storefront_publish_conflict", **kwargs)


def make_erp_audit_writer(record_audit: Callable[..., None], db: Any, auth: Any):
    def write(event):
        record_audit(db, auth, action=f"t15.exception.{event['error_code']}",
                     entity_type="observability", entity_id=event["dedupe_digest"],
                     metadata=event)
    return write


async def emit_persisted_t15_exception(db, kind, *, request_id="", correlation_id="",
        tenant_id="", merchant_id="", market="", dedupe_key="", audit_writer=None,
        audit_writer_factory=None, emitter=None, source_db=None, trusted_tenant_id=None):
    active = emitter or _request_emitter.get() or default_t15_emitter
    if kind not in SIGNAL_KINDS:
        raise T15SignalError(f"unknown T15 signal kind: {kind!r}")
    operation, code = SIGNAL_KINDS[kind]
    safe = lambda v, pattern: str(v or "").strip() if pattern.fullmatch(str(v or "").strip()) else ""
    rid = safe(request_id, _SAFE_ID) or f"t15-{time.time_ns()}"
    cid, tid = safe(correlation_id, _SAFE_ID) or rid, safe(tenant_id, _SAFE_TENANT)
    mid, mkt = safe(merchant_id, _SAFE_ID), safe(market, _SAFE_ID)
    stable = str(dedupe_key).strip() or f"{rid}:{kind}"
    digest = hashlib.sha256(stable.encode()).hexdigest()
    signal = T15ExceptionSignal(kind, operation, code, rid, cid, tid, mid, mkt, digest)
    if source_db not in {CATALOG, ORDER, ERP} or not trusted_tenant_id or trusted_tenant_id != signal.tenant_id:
        active.counters.increment(T15_AUDIT_WRITE_FAILURE_METRIC,
                                  tags={"operation": operation, "error_code": code})
        return T15Emission(signal, False)
    event_key = stable if len(stable) <= 255 else f"{stable[:190]}:{signal.dedupe_digest}"
    values = dict(tenant_id=signal.tenant_id, signal_kind=kind,
                  operation=signal.operation, event_key=event_key,
                  event_digest=signal.dedupe_digest, error_code=signal.error_code,
                  payload=signal.as_dict(), request_id=signal.request_id,
                  correlation_id=signal.correlation_id, dispatch_state="pending")
    try:
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        async with tenant_session_for(ERP, signal.tenant_id) as owner_db:
            dialect = owner_db.bind.dialect.name
            insert = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
            if insert is None:
                raise RuntimeError("unsupported Commerce ERP database dialect")
            result = await owner_db.execute(insert(T15SignalOutbox.__table__).values(**values).on_conflict_do_nothing(
                index_elements=["tenant_id", "signal_kind", "event_digest"]))
            if result.rowcount != 1:
                return T15Emission(signal, True, True, "persisted")
            writer = audit_writer_factory(owner_db) if audit_writer_factory else audit_writer or active.audit_writer
            if writer:
                try:
                    writer(signal.as_dict())
                except Exception:
                    active.counters.increment(T15_AUDIT_WRITE_FAILURE_METRIC,
                        tags={"operation": signal.operation, "error_code": signal.error_code})
            await owner_db.commit()
        active.logger.error("%s", json.dumps(signal.as_dict(), sort_keys=True, separators=(",", ":")))
        active.counters.increment(T15_METRIC_NAME, tags={"operation": operation, "error_code": code})
        return T15Emission(signal, False, True, "persisted")
    except Exception:
        active.logger.error("t15 persistence degraded kind=%s digest=%s", kind, signal.dedupe_digest)
        active.counters.increment(T15_AUDIT_WRITE_FAILURE_METRIC,
            tags={"operation": signal.operation, "error_code": signal.error_code})
        return T15Emission(signal, False, False, "write_failed")
