"""Durable ERP dispatcher for the T15 signal receipt/outbox.

This module deliberately owns no schema changes and no external monitoring
integration.  A caller must inject an adapter with an explicit environment
marker.  With no adapter, the dispatcher fails closed and leaves rows pending.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Protocol
from uuid import uuid4

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from thor_platform.observability.t15_signal_outbox import T15SignalOutbox


log = logging.getLogger("shop.t15.dispatcher")


class T15DispatchAdapter(Protocol):
    """Explicit destination contract for one T15 outbox row.

    ``environment`` must be ``"production"`` or ``"test"``.  Test adapters
    must also set ``is_test_adapter = True``; this prevents a test sink from
    being mistaken for a production alert integration.
    """

    environment: str
    is_test_adapter: bool
    adapter_name: str

    async def dispatch(self, row: T15SignalOutbox, *, idempotency_key: str) -> Any:
        """Deliver one row with its full event digest as the idempotency key."""


class T15AdapterUnavailable(RuntimeError):
    """Raised when a long-running worker has no explicitly configured adapter."""


@dataclass(frozen=True)
class T15DispatchConfig:
    """Operational controls for claiming, leases, retries, and backoff."""

    batch_size: int = 1
    lease_seconds: float = 300.0
    adapter_timeout_seconds: float = 30.0
    max_attempts: int = 5
    base_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 300.0
    retry_jitter_seconds: float = 0.25

    def __post_init__(self) -> None:
        if isinstance(self.batch_size, bool) or self.batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        if self.batch_size > 16:
            raise ValueError("batch_size must be at most 16 for safe leases")
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if (not math.isfinite(self.adapter_timeout_seconds)
                or self.adapter_timeout_seconds <= 0
                or self.adapter_timeout_seconds >= self.lease_seconds):
            raise ValueError(
                "adapter_timeout_seconds must be positive and less than lease_seconds")
        if self.adapter_timeout_seconds * self.batch_size >= self.lease_seconds:
            raise ValueError(
                "adapter timeout multiplied by batch_size must fit inside lease_seconds")
        if isinstance(self.max_attempts, bool) or self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_backoff_seconds < 0:
            raise ValueError("base_backoff_seconds cannot be negative")
        if self.max_backoff_seconds < self.base_backoff_seconds:
            raise ValueError("max_backoff_seconds must cover base backoff")
        if (not math.isfinite(self.retry_jitter_seconds)
                or self.retry_jitter_seconds < 0):
            raise ValueError("retry_jitter_seconds must be finite and non-negative")


@dataclass
class T15DispatchStats:
    """Counters returned by one dispatcher batch."""

    claimed: int = 0
    dispatched: int = 0
    retried: int = 0
    dead: int = 0
    lease_expired_dead: int = 0
    adapter_missing: bool = False
    lease_lost: int = 0

    @property
    def processed(self) -> int:
        return self.dispatched + self.retried + self.dead


SessionFactory = Callable[[], Any]


def _utcnow() -> datetime:
    # The existing model uses timezone-naive DateTime columns and db_base.now().
    return datetime.utcnow()


def _json_log(event: str, **fields: Any) -> None:
    record = {"event": event, "component": "t15_signal_dispatcher", **fields}
    log.info(json.dumps(record, sort_keys=True, default=str))


def _validate_adapter(adapter: T15DispatchAdapter | None) -> None:
    if adapter is None:
        return
    environment = getattr(adapter, "environment", None)
    name = getattr(adapter, "adapter_name", None)
    if environment not in {"production", "test"} or not isinstance(name, str) or not name.strip():
        raise TypeError(
            "T15 adapter requires adapter_name and environment=production|test")
    if environment == "test" and getattr(adapter, "is_test_adapter", False) is not True:
        raise ValueError("test T15 adapters must set is_test_adapter=True")
    if not callable(getattr(adapter, "dispatch", None)):
        raise TypeError("T15 adapter must provide dispatch(row)")


def _backoff_seconds(config: T15DispatchConfig, attempts: int,
                     event_digest: str) -> float:
    delay = config.base_backoff_seconds * (2 ** max(0, attempts - 1))
    delay = min(config.max_backoff_seconds, delay)
    if delay >= config.max_backoff_seconds or config.retry_jitter_seconds == 0:
        return delay
    digest = hashlib.sha256(
        f"{event_digest}:{attempts}".encode("utf-8")).digest()
    unit = int.from_bytes(digest[:8], "big") / float(2**64)
    return min(config.max_backoff_seconds,
               delay + unit * config.retry_jitter_seconds)


_ALLOWED_ERROR_CODES = frozenset({
    "adapter_error",
    "adapter_timeout",
    "adapter_unavailable",
    "invalid_response",
})
_SAFE_ERROR_SUMMARIES = {
    "adapter_error": "adapter dispatch failed",
    "adapter_timeout": "adapter dispatch timed out",
    "adapter_unavailable": "adapter destination unavailable",
    "invalid_response": "adapter response was rejected",
}
_SAFE_EXCEPTION_TYPE = re.compile(r"[^A-Za-z0-9_.-]")


def _safe_error_record(error: BaseException) -> dict[str, str]:
    """Return allowlisted diagnostic metadata without inspecting error text."""
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
        code = "adapter_timeout"
    else:
        candidate = getattr(error, "error_code", None)
        code = candidate if candidate in _ALLOWED_ERROR_CODES else "adapter_error"
    exception_type = _SAFE_EXCEPTION_TYPE.sub("_", type(error).__name__)[:96]
    return {
        "error_code": code,
        "exception_type": exception_type or "UnknownError",
        "summary": _SAFE_ERROR_SUMMARIES[code],
        "diagnostic_id": uuid4().hex,
    }


def _error_text(error: BaseException) -> str:
    """Serialize only safe failure metadata for DB persistence."""
    return json.dumps(_safe_error_record(error), sort_keys=True)


class T15SignalDispatcher:
    """Claim and deliver T15 rows using an injected, explicitly marked adapter."""

    def __init__(
        self,
        adapter: T15DispatchAdapter | None = None,
        *,
        config: T15DispatchConfig | None = None,
    ) -> None:
        _validate_adapter(adapter)
        self.adapter = adapter
        self.config = config or T15DispatchConfig()

    async def dispatch_batch(self, session: AsyncSession) -> T15DispatchStats:
        """Dispatch one batch; missing adapters do not claim or mutate rows."""
        stats = T15DispatchStats()
        self._ensure_clean_supported_session(session)
        if self.adapter is None:
            stats.adapter_missing = True
            _json_log("adapter_missing_fail_closed", state="pending")
            return stats

        claimed = await self._claim_batch(session)
        stats.claimed = len(claimed)
        for row, lease_at, attempt in claimed:
            try:
                async def invoke_adapter() -> Any:
                    result = self.adapter.dispatch(
                        row, idempotency_key=row.event_digest)
                    if inspect.isawaitable(result):
                        return await result
                    return result
                await asyncio.wait_for(
                    invoke_adapter(), timeout=self.config.adapter_timeout_seconds)
            except asyncio.CancelledError:
                # Leave processing + lease intact so another worker can recover it.
                raise
            except Exception as error:  # noqa: BLE001 - adapter boundary
                outcome = await self._record_failure(
                    session, row.id, row.event_digest, lease_at, attempt, error)
                if outcome == "dead":
                    stats.dead += 1
                elif outcome == "retry":
                    stats.retried += 1
                else:
                    stats.lease_lost += 1
            else:
                if await self._record_success(
                        session, row.id, lease_at, attempt):
                    stats.dispatched += 1
                else:
                    stats.lease_lost += 1
        return stats

    async def _claim_batch(
        self, session: AsyncSession,
    ) -> list[tuple[T15SignalOutbox, datetime, int]]:
        """Atomically claim rows, using PG row locks or SQLite BEGIN IMMEDIATE."""
        dialect = session.get_bind().dialect.name
        now = _utcnow()
        lease_cutoff = now - timedelta(seconds=self.config.lease_seconds)

        if dialect == "sqlite":
            # SQLite has no SKIP LOCKED. BEGIN IMMEDIATE serializes the short
            # claim transaction; the adapter is called only after commit.
            await session.execute(text("BEGIN IMMEDIATE"))

        invalid_processing = and_(
            T15SignalOutbox.dispatch_state == "processing",
            T15SignalOutbox.locked_at.is_(None),
        )
        stale_processing = and_(
            T15SignalOutbox.dispatch_state == "processing",
            T15SignalOutbox.locked_at.is_not(None),
            T15SignalOutbox.locked_at <= lease_cutoff,
        )
        pending = and_(
            T15SignalOutbox.dispatch_state == "pending",
            T15SignalOutbox.available_at <= now,
            T15SignalOutbox.attempts < self.config.max_attempts,
        )
        recoverable = and_(stale_processing,
                           T15SignalOutbox.attempts < self.config.max_attempts)

        # Repair invalid processing rows before selecting work. They cannot be
        # leased safely because no owner timestamp exists.
        repaired_dead = await session.execute(
            update(T15SignalOutbox)
            .where(invalid_processing,
                   T15SignalOutbox.attempts >= self.config.max_attempts)
            .values(
                dispatch_state="dead",
                last_error="processing row had no lease timestamp",
                updated_at=now,
            )
        )
        repaired_pending = await session.execute(
            update(T15SignalOutbox)
            .where(invalid_processing,
                   T15SignalOutbox.attempts < self.config.max_attempts)
            .values(
                dispatch_state="pending",
                available_at=now,
                last_error="processing row had no lease timestamp; recovered",
                updated_at=now,
            )
        )
        if repaired_dead.rowcount or repaired_pending.rowcount:
            _json_log("invalid_processing_recovered",
                      pending=int(repaired_pending.rowcount or 0),
                      dead=int(repaired_dead.rowcount or 0))

        # A stale lease that already consumed the last attempt is dead without
        # another adapter call. This prevents a crashed final attempt from
        # remaining processing forever.
        expired_dead = await session.execute(
            update(T15SignalOutbox)
            .where(stale_processing,
                   T15SignalOutbox.attempts >= self.config.max_attempts)
            .values(
                dispatch_state="dead",
                locked_at=None,
                last_error="lease expired after maximum attempts",
                updated_at=now,
            )
        )
        expired_dead_count = int(expired_dead.rowcount or 0)
        if expired_dead_count:
            _json_log("lease_expired_dead", count=expired_dead_count)

        statement = (
            select(T15SignalOutbox)
            .where(or_(pending, recoverable))
            .order_by(T15SignalOutbox.created_at, T15SignalOutbox.id)
            .limit(self.config.batch_size)
        )
        if dialect == "postgresql":
            statement = statement.with_for_update(skip_locked=True)
        rows = list((await session.scalars(statement)).all())
        claimed: list[tuple[T15SignalOutbox, datetime, int]] = []
        for row in rows:
            attempt = int(row.attempts or 0) + 1
            row.dispatch_state = "processing"
            row.locked_at = now
            row.attempts = attempt
            row.updated_at = now
            claimed.append((row, now, attempt))
        await session.commit()
        if claimed:
            _json_log("batch_claimed", count=len(claimed), dialect=dialect)
        return claimed

    async def _record_success(
        self, session: AsyncSession, row_id: str, lease_at: datetime, attempt: int,
    ) -> bool:
        now = _utcnow()
        try:
            result = await session.execute(
                update(T15SignalOutbox)
                .where(
                    T15SignalOutbox.id == row_id,
                    T15SignalOutbox.dispatch_state == "processing",
                    T15SignalOutbox.locked_at == lease_at,
                    T15SignalOutbox.attempts == attempt,
                )
                .values(
                    dispatch_state="dispatched",
                    locked_at=None,
                    dispatched_at=now,
                    last_error="",
                    updated_at=now,
                )
            )
            await session.commit()
        except Exception:  # noqa: BLE001 - keep worker alive after DB failure
            await session.rollback()
            _json_log("dispatch_state_write_failed", row_id=row_id, state="dispatched")
            return False
        if result.rowcount != 1:
            _json_log("lease_lost", row_id=row_id, desired_state="dispatched")
            return False
        _json_log("row_dispatched", row_id=row_id, attempts=attempt,
                  adapter=self.adapter.adapter_name if self.adapter else "")
        return True

    async def _record_failure(
        self, session: AsyncSession, row_id: str, event_digest: str,
        lease_at: datetime, attempt: int,
        error: BaseException,
    ) -> str:
        now = _utcnow()
        safe_error = _safe_error_record(error)
        last_error = json.dumps(safe_error, sort_keys=True)
        terminal = attempt >= self.config.max_attempts
        values = {
            "dispatch_state": "dead" if terminal else "pending",
            "locked_at": None,
            "available_at": now + timedelta(
                seconds=_backoff_seconds(
                    self.config, attempt, event_digest)),
            "last_error": last_error,
            "updated_at": now,
        }
        try:
            result = await session.execute(
                update(T15SignalOutbox)
                .where(
                    T15SignalOutbox.id == row_id,
                    T15SignalOutbox.dispatch_state == "processing",
                    T15SignalOutbox.locked_at == lease_at,
                    T15SignalOutbox.attempts == attempt,
                )
                .values(**values)
            )
            await session.commit()
        except Exception:  # noqa: BLE001 - keep worker alive after DB failure
            await session.rollback()
            _json_log("dispatch_state_write_failed", row_id=row_id,
                      state=values["dispatch_state"])
            return "lease_lost"
        if result.rowcount != 1:
            _json_log("lease_lost", row_id=row_id,
                      desired_state=values["dispatch_state"])
            return "lease_lost"
        state = values["dispatch_state"]
        _json_log("row_dead" if terminal else "row_retry_scheduled",
                  row_id=row_id, attempts=attempt, **safe_error,
                  available_at=values["available_at"])
        return "dead" if terminal else "retry"

    @staticmethod
    def _ensure_clean_supported_session(session: AsyncSession) -> None:
        if session.in_transaction():
            raise RuntimeError(
                "T15 dispatcher requires a dedicated clean session; refusing rollback")
        dialect = getattr(session.get_bind().dialect, "name", "")
        if dialect not in {"postgresql", "sqlite"}:
            raise RuntimeError(
                f"T15 dispatcher does not support database dialect {dialect!r}")


async def dispatch_t15_signal_batch(
    session: AsyncSession,
    adapter: T15DispatchAdapter | None = None,
    *,
    config: T15DispatchConfig | None = None,
) -> T15DispatchStats:
    """Functional entry point for service jobs and tests."""
    return await T15SignalDispatcher(adapter, config=config).dispatch_batch(session)
