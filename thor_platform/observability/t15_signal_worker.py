"""One-shot and long-running worker entrypoint for the T15 ERP outbox.

The CLI intentionally has no built-in external destination.  Production must
wire an approved adapter through the Python worker API; a missing adapter is a
visible fail-closed state and leaves rows pending.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from thor_platform.db import reset_context, set_service_context
from thor_platform.db_bindings import ERP
from thor_platform.db import session_for
from thor_platform.observability.t15_signal_dispatcher import (
    T15AdapterUnavailable,
    T15DispatchAdapter,
    T15DispatchConfig,
    T15DispatchStats,
    T15SignalDispatcher,
)


log = logging.getLogger("shop.t15.worker")


async def run_t15_worker(
    session_factory: Any,
    adapter: T15DispatchAdapter | None = None,
    *,
    config: T15DispatchConfig | None = None,
    interval_seconds: float = 2.0,
    stop_event: asyncio.Event | None = None,
    once: bool = False,
) -> T15DispatchStats:
    """Run batches until stopped, or return after one batch when ``once``."""
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    stop = stop_event or asyncio.Event()
    dispatcher = T15SignalDispatcher(adapter, config=config)
    if adapter is None and not once:
        log.error("t15 worker unhealthy: no dispatch adapter configured")
        raise T15AdapterUnavailable(
            "long-running T15 worker requires an explicit dispatch adapter")
    latest = T15DispatchStats()
    while True:
        async with session_factory() as session:
            latest = await dispatcher.dispatch_batch(session)
        if once:
            return latest
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
        return latest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dispatch T15 ERP signal outbox")
    parser.add_argument("--once", action="store_true", help="run one batch and exit")
    parser.add_argument("--interval-seconds", type=float, default=2.0)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--lease-seconds", type=float, default=300.0)
    parser.add_argument("--adapter-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--base-backoff-seconds", type=float, default=1.0)
    parser.add_argument("--max-backoff-seconds", type=float, default=300.0)
    parser.add_argument("--retry-jitter-seconds", type=float, default=0.25)
    parser.add_argument(
        "--database-url",
        default=os.getenv("ERP_DATABASE_URL", ""),
        help="database URL; defaults only to ERP_DATABASE_URL",
    )
    return parser


async def _main(args: argparse.Namespace) -> int:
    if not args.database_url:
        raise SystemExit("database URL is required; refusing implicit fallback")
    engine = create_async_engine(args.database_url, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with maker() as session:
            await set_service_context(session)
            try:
                yield session
            finally:
                await reset_context(session)

    # No default adapter is intentionally created here. This is an explicit
    # production fail-closed CLI, not a claim that an external alert sink exists.
    config = T15DispatchConfig(
        batch_size=args.batch_size,
        lease_seconds=args.lease_seconds,
        adapter_timeout_seconds=args.adapter_timeout_seconds,
        max_attempts=args.max_attempts,
        base_backoff_seconds=args.base_backoff_seconds,
        max_backoff_seconds=args.max_backoff_seconds,
        retry_jitter_seconds=args.retry_jitter_seconds,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await run_t15_worker(
            session_factory, adapter=None, config=config,
            interval_seconds=args.interval_seconds, stop_event=stop,
            once=args.once,
        )
    finally:
        await engine.dispose()
    return 0


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    args = _parser().parse_args()
    raise SystemExit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
