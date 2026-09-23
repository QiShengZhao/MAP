"""Durable dispatch intents for committed local executions."""

from datetime import datetime, timedelta
import logging

from sqlalchemy import and_, func, or_, select, text, update

from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                Run, RunEvent, RunStatus, Session, WorkflowRun)
from thor.scheduling.queue import RunQueue
from thor_platform import db as db_mod
from thor_platform.db_base import uid


log = logging.getLogger(__name__)


class DispatchOutboxError(ValueError):
    """Raised before contradictory execution facts enter the outbox."""


def _required_identity(name: str, value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise DispatchOutboxError(f"{name} is required")
    return value


def _status_value(value) -> str:
    return str(getattr(value, "value", value))


def _validate_run_dispatch(
        run: Run, *, resume: bool, manual_resume: bool,
        dispatch_generation: int) -> None:
    """Enforce the mutually exclusive Run dispatch truth table."""
    try:
        generation = int(dispatch_generation)
        run_generation = int(run.dispatch_generation or 0)
    except (TypeError, ValueError) as exc:
        raise DispatchOutboxError("dispatch generation is invalid") from exc
    if generation < 0:
        raise DispatchOutboxError("dispatch generation cannot be negative")

    status = _status_value(run.status)
    initial = (
        not resume and not manual_resume and generation == 0
        and run_generation == 0 and status == RunStatus.queued.value
    )
    manual = (
        resume and manual_resume and generation == 0
        and run_generation == 0 and status == RunStatus.queued.value
    )
    system = (
        resume and not manual_resume and generation > 0
        and generation == run_generation
        and status == RunStatus.waiting_children.value
    )
    if not (initial or manual or system):
        raise DispatchOutboxError("run dispatch facts do not match truth table")


class ExecutionDispatchOutboxService:
    """Creates an intent in the same transaction as its execution."""

    @staticmethod
    async def fail_dead_run_deliveries(db, *, limit: int = 100) -> int:
        """Close exhausted Run deliveries without overwriting newer execution.

        Callers own the transaction. The conditional UPDATE rechecks status,
        generation and the dead intent; no Redis availability is required.
        """
        if limit < 1:
            return 0
        eligible = and_(
            ExecutionDispatchOutbox.execution_kind == "run",
            ExecutionDispatchOutbox.status == "dead",
            ExecutionDispatchOutbox.tenant_id == Run.tenant_id,
            ExecutionDispatchOutbox.execution_id == Run.id,
            ExecutionDispatchOutbox.invocation_id == Run.invocation_id,
            ExecutionDispatchOutbox.application_id == Run.application_id,
            ExecutionDispatchOutbox.dispatch_generation == Run.dispatch_generation,
            or_(
                and_(Run.status == RunStatus.queued,
                     Run.dispatch_generation == 0),
                and_(Run.status == RunStatus.waiting_children,
                     Run.dispatch_generation > 0,
                     ExecutionDispatchOutbox.resume.is_(True)),
            ),
        )
        candidates = list((await db.execute(
            select(
                ExecutionDispatchOutbox.id,
                ExecutionDispatchOutbox.tenant_id,
                ExecutionDispatchOutbox.execution_id,
            ).join(
                Run, ExecutionDispatchOutbox.execution_id == Run.id)
            .where(eligible)
            .order_by(ExecutionDispatchOutbox.created_at,
                      ExecutionDispatchOutbox.id).limit(limit)
        )).all())
        failed = 0
        for intent_id, tenant_id, run_id in candidates:
            still_dead = select(ExecutionDispatchOutbox.id).where(
                eligible, ExecutionDispatchOutbox.id == intent_id,
            ).exists()
            result = await db.execute(update(Run).where(
                Run.id == run_id,
                Run.tenant_id == tenant_id,
                still_dead,
            ).values(
                status=RunStatus.failed,
                status_reason="dispatch_dead",
                error=f"dispatch unavailable:{intent_id}",
                finished_at=datetime.utcnow(),
            ).execution_options(synchronize_session=False))
            changed = int(result.rowcount or 0)
            if not changed:
                continue
            sequence = int(await db.scalar(select(func.coalesce(
                func.max(RunEvent.seq), 0)).where(
                    RunEvent.tenant_id == tenant_id,
                    RunEvent.run_id == run_id,
                )) or 0) + 1
            db.add(RunEvent(
                tenant_id=tenant_id,
                run_id=run_id,
                seq=sequence,
                type="run.failed",
                payload={
                    "reason": "dispatch_dead",
                    "diagnostic": f"dispatch unavailable:{intent_id}",
                },
            ))
            failed += changed
        if failed:
            await db.flush()
        return failed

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

    @staticmethod
    async def enqueue_run(
            db, *, run: Run, invocation: ExecutionInvocation,
            tenant_id: str, application_id: str, workspace_id: str,
            resume: bool, manual_resume: bool,
            dispatch_generation: int) -> ExecutionDispatchOutbox:
        """Persist one validated Run delivery intent without committing."""
        tenant_id = _required_identity("tenant id", tenant_id)
        application_id = _required_identity("application id", application_id)
        workspace_id = _required_identity("workspace id", workspace_id)
        if (
            not run.id
            or not run.invocation_id
            or run.tenant_id != tenant_id
            or run.invocation_id != invocation.id
        ):
            raise DispatchOutboxError("run and invocation do not match")
        if (
            invocation.tenant_id != tenant_id
            or invocation.execution_kind != "run"
            or invocation.execution_id != run.id
        ):
            raise DispatchOutboxError("invocation does not identify run")
        if (
            run.application_id != application_id
            or invocation.application_id != application_id
        ):
            raise DispatchOutboxError("run application identity does not match")

        session = await db.scalar(select(Session).where(
            Session.id == run.session_id,
            Session.tenant_id == tenant_id,
        ))
        if (
            session is None
            or session.workspace_id != workspace_id
            or session.application_id != application_id
        ):
            raise DispatchOutboxError("run session identity does not match")

        _validate_run_dispatch(
            run, resume=bool(resume), manual_resume=bool(manual_resume),
            dispatch_generation=dispatch_generation,
        )
        generation = int(dispatch_generation)
        existing = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.tenant_id == tenant_id,
            ExecutionDispatchOutbox.execution_kind == "run",
            ExecutionDispatchOutbox.execution_id == run.id,
            ExecutionDispatchOutbox.dispatch_generation == generation,
        ))
        if existing:
            if (
                existing.invocation_id != invocation.id
                or existing.application_id != application_id
            ):
                raise DispatchOutboxError(
                    "existing run dispatch intent contradicts requested facts")
            if resume and manual_resume and generation == 0:
                if existing.resume and existing.status in {
                        "pending", "dispatching"}:
                    return existing
                existing.resume = True
                existing.status = "pending"
                existing.attempts = 0
                existing.available_at = datetime.utcnow()
                existing.dispatched_at = None
                existing.locked_at = None
                existing.lock_token = ""
                existing.last_error = ""
                await db.flush()
                return existing
            if bool(existing.resume) != bool(resume):
                raise DispatchOutboxError(
                    "existing run dispatch intent contradicts requested facts")
            return existing

        row = ExecutionDispatchOutbox(
            tenant_id=tenant_id,
            invocation_id=invocation.id,
            execution_kind="run",
            execution_id=run.id,
            application_id=application_id,
            resume=bool(resume),
            dispatch_generation=generation,
        )
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def is_current_run_delivery(
            *, tenant_id: str, run_id: str, workspace_id: str,
            application_id: str, resume: bool, manual_resume: bool,
            dispatch_generation: int) -> bool:
        """Validate one queued Run payload against current durable facts.

        A generation-zero intent may change from initial to manual resume when
        a paused Run is resumed.  Old Redis/Pending Entry List messages remain
        physically present until ACK, so workers must reject a superseded mode
        before invoking Runner.
        """
        try:
            generation = int(dispatch_generation)
        except (TypeError, ValueError):
            return False
        if generation < 0:
            return False
        tenant_id = str(tenant_id or "").strip()
        run_id = str(run_id or "").strip()
        workspace_id = str(workspace_id or "").strip()
        application_id = str(application_id or "").strip()
        if not all((tenant_id, run_id, workspace_id, application_id)):
            return False

        async with db_mod.session_factory() as db:
            result = await db.execute(
                select(Run, Session)
                .select_from(Run)
                .join(Session, and_(
                    Session.id == Run.session_id,
                    Session.tenant_id == Run.tenant_id,
                ))
                .where(Run.id == run_id, Run.tenant_id == tenant_id)
            )
            facts = result.first()
            if facts is None:
                return False
            run, session = facts
            if (
                run.application_id != application_id
                or session.application_id != application_id
                or session.workspace_id != workspace_id
            ):
                return False

            row = await db.scalar(select(ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.tenant_id == tenant_id,
                ExecutionDispatchOutbox.execution_kind == "run",
                ExecutionDispatchOutbox.execution_id == run_id,
                ExecutionDispatchOutbox.dispatch_generation == generation,
            ))
            if row is None:
                if resume or manual_resume or generation != 0:
                    return False
            else:
                invocation = await db.scalar(select(
                    ExecutionInvocation).where(
                        ExecutionInvocation.id == row.invocation_id,
                        ExecutionInvocation.tenant_id == tenant_id,
                        ExecutionInvocation.execution_kind == "run",
                        ExecutionInvocation.execution_id == run_id,
                ))
                if (
                    invocation is None
                    or row.invocation_id != run.invocation_id
                    or row.application_id != application_id
                    or invocation.application_id != application_id
                    or bool(row.resume) != bool(resume)
                ):
                    return False

            expected_manual = bool(resume and generation == 0)
            if bool(manual_resume) != expected_manual:
                return False
            if _status_value(run.status) == RunStatus.running.value:
                # A worker may die after Runner transitioned the Run but
                # before ACK.  The PEL claimant is still the current delivery
                # when its durable generation/mode matches.
                return int(run.dispatch_generation or 0) == generation
            try:
                _validate_run_dispatch(
                    run,
                    resume=bool(resume),
                    manual_resume=bool(manual_resume),
                    dispatch_generation=generation,
                )
            except DispatchOutboxError:
                return False
            return True


class ExecutionDispatchOutboxRelay:
    """Publishes committed intents to the idempotent runtime queue."""

    LEASE_SECONDS = 60
    MAX_ATTEMPTS = 8
    MAX_RETRY_SECONDS = 300

    @classmethod
    async def rearm_missing_deliveries(
            cls, *, limit: int = 32) -> int:
        """Re-open live intents whose exact Redis delivery disappeared.

        Redis Streams and their idempotency markers are delivery state, not
        the source of truth. A row is eligible only while its execution is at
        the exact state that awaits that delivery. Terminal, paused,
        approval-blocked, stale, and superseded Run generations are excluded.
        """
        if limit < 1:
            return 0
        now = datetime.utcnow()
        async with db_mod.session_factory() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            live_workflow_delivery = or_(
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
            workflow_query = (
                select(ExecutionDispatchOutbox)
                .join(WorkflowRun, and_(
                    WorkflowRun.id == ExecutionDispatchOutbox.execution_id,
                    WorkflowRun.tenant_id
                    == ExecutionDispatchOutbox.tenant_id,
                ))
                .where(
                    ExecutionDispatchOutbox.status == "dispatched",
                    ExecutionDispatchOutbox.execution_kind == "workflow_run",
                    live_workflow_delivery,
                )
                .order_by(
                    ExecutionDispatchOutbox.created_at,
                    ExecutionDispatchOutbox.id,
                )
                .limit(limit)
            )
            live_run_delivery = or_(
                and_(
                    ExecutionDispatchOutbox.dispatch_generation == 0,
                    Run.dispatch_generation == 0,
                    Run.status == RunStatus.queued,
                ),
                and_(
                    ExecutionDispatchOutbox.dispatch_generation > 0,
                    ExecutionDispatchOutbox.resume.is_(True),
                    Run.status == RunStatus.waiting_children,
                    Run.dispatch_generation
                    == ExecutionDispatchOutbox.dispatch_generation,
                ),
            )
            run_query = (
                select(ExecutionDispatchOutbox)
                .join(Run, and_(
                    Run.id == ExecutionDispatchOutbox.execution_id,
                    Run.tenant_id == ExecutionDispatchOutbox.tenant_id,
                ))
                .where(
                    ExecutionDispatchOutbox.status == "dispatched",
                    ExecutionDispatchOutbox.execution_kind == "run",
                    live_run_delivery,
                )
                .order_by(
                    ExecutionDispatchOutbox.created_at,
                    ExecutionDispatchOutbox.id,
                )
                .limit(limit)
            )
            if dialect == "postgresql":
                workflow_query = workflow_query.with_for_update(
                    skip_locked=True)
                run_query = run_query.with_for_update(skip_locked=True)
            rows = list((await db.scalars(workflow_query)).all())
            rows.extend(list((await db.scalars(run_query)).all()))
            rows.sort(key=lambda row: (row.created_at, row.id))
            rows = rows[:limit]
            rearmed = 0
            for row in rows:
                generation = int(row.dispatch_generation or 0)
                kind = (
                    "workflow" if row.execution_kind == "workflow_run"
                    else "run")
                manual_resume = bool(row.resume and generation == 0)
                if await RunQueue.delivery_exists(
                        row.execution_id, generation, kind=kind,
                        resume=bool(row.resume),
                        manual_resume=manual_resume):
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
    async def rearm_missing_workflow_deliveries(
            cls, *, limit: int = 32) -> int:
        """Compatibility entry point; recovery now covers both execution kinds."""
        return await cls.rearm_missing_deliveries(limit=limit)

    @staticmethod
    async def _run_claim_facts(db, row: ExecutionDispatchOutbox) -> dict:
        result = await db.execute(
            select(Run, Session, ExecutionInvocation)
            .select_from(Run)
            .join(Session, and_(
                Session.id == Run.session_id,
                Session.tenant_id == Run.tenant_id,
            ))
            .join(ExecutionInvocation, and_(
                ExecutionInvocation.id == Run.invocation_id,
                ExecutionInvocation.tenant_id == Run.tenant_id,
                ExecutionInvocation.execution_kind == "run",
                ExecutionInvocation.execution_id == Run.id,
            ))
            .where(
                Run.id == row.execution_id,
                Run.tenant_id == row.tenant_id,
            )
        )
        facts = result.first()
        if facts is None:
            raise DispatchOutboxError("run dispatch identity is incomplete")
        run, session, invocation = facts
        if (
            row.invocation_id != invocation.id
            or not row.application_id
            or row.application_id != run.application_id
            or row.application_id != session.application_id
            or row.application_id != invocation.application_id
            or not str(session.workspace_id or "").strip()
        ):
            raise DispatchOutboxError("run dispatch identity does not match")
        generation = int(row.dispatch_generation or 0)
        manual_resume = bool(row.resume and generation == 0)
        _validate_run_dispatch(
            run, resume=bool(row.resume), manual_resume=manual_resume,
            dispatch_generation=generation,
        )
        return {
            "workspace_id": str(session.workspace_id),
            "manual_resume": manual_resume,
        }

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
                claim = {
                    "id": row.id,
                    "token": token,
                    "tenant_id": row.tenant_id,
                    "execution_id": row.execution_id,
                    "execution_kind": row.execution_kind,
                    "application_id": row.application_id,
                    "resume": row.resume,
                    "dispatch_generation": row.dispatch_generation,
                    "workspace_id": "",
                    "manual_resume": False,
                    "identity_error": False,
                }
                if row.execution_kind == "run":
                    try:
                        claim.update(await cls._run_claim_facts(db, row))
                    except DispatchOutboxError:
                        claim["identity_error"] = True
                claimed.append(claim)
            await db.commit()

        delivered = 0
        for claim in claimed:
            try:
                if claim["identity_error"]:
                    raise DispatchOutboxError(
                        "run dispatch identity is invalid")
                enqueue_kwargs = {
                    "resume": claim["resume"],
                    "kind": (
                        "workflow"
                        if claim["execution_kind"] == "workflow_run"
                        else "run"),
                    "application_id": claim["application_id"],
                    "dispatch_generation": claim["dispatch_generation"],
                    "defer_if_locked": bool(claim["resume"]),
                }
                if claim["execution_kind"] == "run":
                    enqueue_kwargs.update({
                        "workspace_id": claim["workspace_id"],
                        "manual_resume": claim["manual_resume"],
                    })
                queued = await RunQueue.enqueue(
                    claim["tenant_id"], claim["execution_id"],
                    **enqueue_kwargs)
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
            except Exception as exc:
                diagnostic_id = uid()
                identity_error = isinstance(exc, DispatchOutboxError)
                diagnostic_kind = (
                    "dispatch_identity_invalid" if identity_error
                    else "queue_unavailable")
                log.warning("execution dispatch failed; kind=%s "
                            "diagnostic_id=%s", diagnostic_kind,
                            diagnostic_id)
                async with db_mod.session_factory() as db:
                    row = await db.scalar(select(ExecutionDispatchOutbox).where(
                        ExecutionDispatchOutbox.id == claim["id"],
                        ExecutionDispatchOutbox.status == "dispatching",
                        ExecutionDispatchOutbox.lock_token == claim["token"],
                    ))
                    if row:
                        exhausted = row.attempts >= cls.MAX_ATTEMPTS
                        row.status = "dead" if exhausted else "pending"
                        retry_seconds = min(
                            cls.MAX_RETRY_SECONDS,
                            2 ** min(row.attempts, 8))
                        row.available_at = datetime.utcnow() + timedelta(
                            seconds=retry_seconds)
                        row.locked_at = None
                        row.lock_token = ""
                        row.last_error = f"{diagnostic_kind}:{diagnostic_id}"
                        await db.commit()
                        if exhausted and row.execution_kind == "run":
                            # Close in a separate transaction so recovery does
                            # not take an outbox -> Run lock order. The scheduler
                            # repeats this if the relay dies after dead commit.
                            await ExecutionDispatchOutboxService.fail_dead_run_deliveries(db)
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
