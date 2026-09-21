"""Durable dispatch intents for committed local executions."""

from datetime import datetime, timedelta
import logging

from sqlalchemy import and_, or_, select, text

from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                WorkflowRun)
from thor.scheduling.queue import RunQueue
from thor_platform import db as db_mod
from thor_platform.db_base import uid


log = logging.getLogger(__name__)


class DispatchOutboxError(ValueError):
    """Raised before contradictory execution facts enter the outbox."""


class ExecutionDispatchOutboxService:
    """Creates an intent in the same transaction as its execution."""

    @staticmethod
    async def enqueue_workflow(
            db, *, run: WorkflowRun,
            invocation: ExecutionInvocation, resume: bool = False,
            dispatch_generation: int = 0) -> ExecutionDispatchOutbox:
        if (not run.id or not run.tenant_id or not run.invocation_id
                or run.invocation_id != invocation.id):
            raise DispatchOutboxError(
                "workflow run and invocation do not match")
        if (invocation.tenant_id != run.tenant_id
                or invocation.execution_kind != "workflow_run"
                or invocation.execution_id != run.id):
            raise DispatchOutboxError(
                "invocation does not identify workflow run")
        generation = int(dispatch_generation)
        if generation < 0:
            raise DispatchOutboxError(
                "dispatch generation cannot be negative")
        if resume and generation < 1:
            raise DispatchOutboxError(
                "resume dispatch requires a positive generation")
        if resume and generation != int(run.dispatch_generation or 0):
            raise DispatchOutboxError(
                "resume generation does not match workflow run")
        if not resume and generation != 0:
            raise DispatchOutboxError(
                "initial workflow dispatch must use generation zero")
        existing = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.tenant_id == run.tenant_id,
            ExecutionDispatchOutbox.execution_kind == "workflow_run",
            ExecutionDispatchOutbox.execution_id == run.id,
            ExecutionDispatchOutbox.dispatch_generation == generation))
        if existing:
            return existing
        row = ExecutionDispatchOutbox(
            tenant_id=run.tenant_id,
            invocation_id=invocation.id,
            execution_kind="workflow_run",
            execution_id=run.id,
            application_id=invocation.application_id,
            resume=resume,
            dispatch_generation=generation,
        )
        db.add(row)
        await db.flush()
        return row


class ExecutionDispatchOutboxRelay:
    """Publishes committed intents to the idempotent runtime queue."""

    LEASE_SECONDS = 60
    MAX_ATTEMPTS = 8
    MAX_RETRY_SECONDS = 300

    @classmethod
    async def rearm_missing_workflow_deliveries(
            cls, *, limit: int = 32) -> int:
        """Re-open live workflow intents whose Redis delivery disappeared.

        Redis Streams and their idempotency markers are delivery state, not
        the source of truth.  A dispatched outbox row is eligible only while
        its workflow is still at the exact state that awaits that delivery;
        terminal or superseded generations must never be replayed.
        """
        if limit < 1:
            return 0
        now = datetime.utcnow()
        async with db_mod.session_factory() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            live_delivery = or_(
                and_(
                    ExecutionDispatchOutbox.dispatch_generation == 0,
                    WorkflowRun.status == "queued",
                ),
                and_(
                    ExecutionDispatchOutbox.dispatch_generation > 0,
                    WorkflowRun.status == "waiting_children",
                    WorkflowRun.dispatch_generation
                    == ExecutionDispatchOutbox.dispatch_generation,
                ),
            )
            query = (
                select(ExecutionDispatchOutbox)
                .join(WorkflowRun, and_(
                    WorkflowRun.id == ExecutionDispatchOutbox.execution_id,
                    WorkflowRun.tenant_id
                    == ExecutionDispatchOutbox.tenant_id,
                ))
                .where(
                    ExecutionDispatchOutbox.status == "dispatched",
                    ExecutionDispatchOutbox.execution_kind == "workflow_run",
                    live_delivery,
                )
                .order_by(
                    ExecutionDispatchOutbox.created_at,
                    ExecutionDispatchOutbox.id,
                )
                .limit(limit)
            )
            if dialect == "postgresql":
                query = query.with_for_update(skip_locked=True)
            rows = list((await db.scalars(query)).all())
            rearmed = 0
            for row in rows:
                generation = int(row.dispatch_generation or 0)
                if await RunQueue.delivery_exists(
                        row.execution_id, generation):
                    continue
                row.status = "pending"
                row.available_at = now
                row.dispatched_at = None
                row.locked_at = None
                row.lock_token = ""
                row.last_error = ""
                rearmed += 1
            await db.commit()
            return rearmed

    @classmethod
    async def dispatch_due(
            cls, *, limit: int = 32,
            execution_id: str | None = None) -> int:
        if limit < 1:
            return 0
        now = datetime.utcnow()
        lease_expired_at = now - timedelta(seconds=cls.LEASE_SECONDS)
        async with db_mod.session_factory() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            due = or_(
                (ExecutionDispatchOutbox.status == "pending")
                & (ExecutionDispatchOutbox.available_at <= now),
                (ExecutionDispatchOutbox.status == "dispatching")
                & (ExecutionDispatchOutbox.locked_at <= lease_expired_at),
            )
            query = (select(ExecutionDispatchOutbox).where(due)
                     .order_by(ExecutionDispatchOutbox.created_at)
                     .limit(limit))
            if execution_id is not None:
                query = query.where(
                    ExecutionDispatchOutbox.execution_id == execution_id)
            if dialect == "postgresql":
                query = query.with_for_update(skip_locked=True)
            rows = list((await db.scalars(query)).all())
            claimed = []
            for row in rows:
                token = uid()
                row.status = "dispatching"
                row.locked_at = now
                row.lock_token = token
                row.attempts += 1
                claimed.append({
                    "id": row.id,
                    "token": token,
                    "tenant_id": row.tenant_id,
                    "execution_id": row.execution_id,
                    "execution_kind": row.execution_kind,
                    "application_id": row.application_id,
                    "resume": row.resume,
                    "dispatch_generation": row.dispatch_generation,
                })
            await db.commit()

        delivered = 0
        for claim in claimed:
            try:
                queued = await RunQueue.enqueue(
                    claim["tenant_id"], claim["execution_id"],
                    resume=claim["resume"],
                    kind=("workflow"
                          if claim["execution_kind"] == "workflow_run"
                          else "run"),
                    application_id=claim["application_id"],
                    dispatch_generation=claim["dispatch_generation"],
                    defer_if_locked=bool(claim["resume"]))
                if queued is None:
                    async with db_mod.session_factory() as db:
                        row = await db.scalar(select(
                            ExecutionDispatchOutbox).where(
                                ExecutionDispatchOutbox.id == claim["id"],
                                ExecutionDispatchOutbox.status
                                == "dispatching",
                                ExecutionDispatchOutbox.lock_token
                                == claim["token"],
                            ))
                        if row:
                            row.status = "pending"
                            row.attempts = max(0, row.attempts - 1)
                            row.available_at = datetime.utcnow()
                            row.locked_at = None
                            row.lock_token = ""
                            await db.commit()
                    continue
            except Exception:
                diagnostic_id = uid()
                log.warning(
                    "execution dispatch queue unavailable; diagnostic_id=%s",
                    diagnostic_id)
                async with db_mod.session_factory() as db:
                    row = await db.scalar(select(ExecutionDispatchOutbox).where(
                        ExecutionDispatchOutbox.id == claim["id"],
                        ExecutionDispatchOutbox.status == "dispatching",
                        ExecutionDispatchOutbox.lock_token == claim["token"],
                    ))
                    if row:
                        row.status = (
                            "dead" if row.attempts >= cls.MAX_ATTEMPTS
                            else "pending")
                        retry_seconds = min(
                            cls.MAX_RETRY_SECONDS,
                            2 ** min(row.attempts, 8))
                        row.available_at = datetime.utcnow() + timedelta(
                            seconds=retry_seconds)
                        row.locked_at = None
                        row.lock_token = ""
                        row.last_error = f"queue_unavailable:{diagnostic_id}"
                        await db.commit()
                continue
            async with db_mod.session_factory() as db:
                row = await db.scalar(select(ExecutionDispatchOutbox).where(
                    ExecutionDispatchOutbox.id == claim["id"],
                    ExecutionDispatchOutbox.status == "dispatching",
                    ExecutionDispatchOutbox.lock_token == claim["token"],
                ))
                if not row:
                    continue
                row.status = "dispatched"
                row.dispatched_at = datetime.utcnow()
                row.locked_at = None
                row.lock_token = ""
                row.last_error = ""
                await db.commit()
                delivered += 1
        return delivered
