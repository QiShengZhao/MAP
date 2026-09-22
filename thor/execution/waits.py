"""Durable wait/result coordination for cross-execution calls."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from sqlalchemy import select, text

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (ExecutionInvocation, Run, RunStatus, Session,
                                WorkflowNodeRun, WorkflowRun)
from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService
from thor_platform import db as db_mod
from thor_platform.redis_client import redis_client


class ExecutionWaitError(ValueError):
    """Raised before contradictory wait facts are persisted."""


class ExecutionWaitService:
    """Owns W2W wait creation, settlement, and parent suspension facts."""

    TERMINAL_CHILD_STATUSES = {"completed", "failed", "cancelled"}
    ACTIVE_WAIT_STATUSES = {"pending", "ready"}

    @staticmethod
    def _lock_if_postgresql(db, query):
        if db.get_bind().dialect.name == "postgresql":
            return query.with_for_update()
        return query

    @classmethod
    async def _lock_parent_and_active_waits(
            cls, db, *, tenant_id: str,
            parent_execution_id: str) -> tuple[WorkflowRun | None,
                                                list[ExecutionWait]]:
        """Use one global lock order: parent first, then waits by id."""
        parent_query = (select(WorkflowRun).where(
            WorkflowRun.id == parent_execution_id,
            WorkflowRun.tenant_id == tenant_id)
            .order_by(WorkflowRun.id))
        parent = await db.scalar(cls._lock_if_postgresql(db, parent_query))
        if not parent:
            return None, []
        waits_query = (select(ExecutionWait).where(
            ExecutionWait.tenant_id == tenant_id,
            ExecutionWait.parent_execution_kind == "workflow_run",
            ExecutionWait.parent_execution_id == parent_execution_id,
            ExecutionWait.status.in_(cls.ACTIVE_WAIT_STATUSES),
        ).order_by(ExecutionWait.id))
        waits = list((await db.scalars(
            cls._lock_if_postgresql(db, waits_query))).all())
        return parent, waits

    @classmethod
    async def _lock_run_parent_and_active_waits(
            cls, db, *, tenant_id: str,
            parent_execution_id: str) -> tuple[Run | None,
                                                list[ExecutionWait]]:
        """Use the same parent-then-wait lock order for run-to-run waits."""
        parent_query = (select(Run).where(
            Run.id == parent_execution_id,
            Run.tenant_id == tenant_id)
            .order_by(Run.id))
        parent = await db.scalar(cls._lock_if_postgresql(db, parent_query))
        if not parent:
            return None, []
        waits_query = (select(ExecutionWait).where(
            ExecutionWait.tenant_id == tenant_id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.parent_execution_id == parent_execution_id,
            ExecutionWait.status.in_(cls.ACTIVE_WAIT_STATUSES),
        ).order_by(ExecutionWait.id))
        waits = list((await db.scalars(
            cls._lock_if_postgresql(db, waits_query))).all())
        return parent, waits

    @staticmethod
    def _positive_generation(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ExecutionWaitError(
                "run wait requires a positive resume generation")
        return value

    @staticmethod
    def _run_status(run: Run) -> str:
        return str(getattr(run.status, "value", run.status))

    @classmethod
    def _run_result(cls, child_run: Run) -> tuple[str, dict, str]:
        status = cls._run_status(child_run)
        if status not in cls.TERMINAL_CHILD_STATUSES:
            raise ExecutionWaitError("child run is not terminal")
        payload = child_run.output_payload
        if not isinstance(payload, dict):
            raise ExecutionWaitError("child run output is invalid")
        schema = payload.get("schema_version")
        output_status = payload.get("status")
        content = payload.get("content")
        error = payload.get("error")
        if (isinstance(schema, bool) or schema != 1
                or output_status != status
                or not isinstance(content, str)
                or not isinstance(error, dict)):
            raise ExecutionWaitError("child run output is invalid")
        if status == "completed":
            if error:
                raise ExecutionWaitError(
                    "completed child output cannot contain an error")
            error_text = ""
            normalized_error = {}
        else:
            code = error.get("code")
            message = error.get("message")
            if (not isinstance(code, str) or not code.strip()
                    or not isinstance(message, str) or not message.strip()):
                raise ExecutionWaitError("child run error output is invalid")
            error_text = message[:2000]
            normalized_error = {
                "code": code[:128],
                "message": error_text,
            }
        return status, {
            "schema_version": 1,
            "status": status,
            "content": content,
            "error": normalized_error,
        }, error_text

    @staticmethod
    async def create_workflow_wait(
            db, *, parent_run: WorkflowRun, parent_node_id: str,
            child_run: WorkflowRun,
            child_invocation: ExecutionInvocation,
            deadline_at: datetime | None) -> ExecutionWait:
        node_id = str(parent_node_id or "").strip()
        if not node_id:
            raise ExecutionWaitError("parent node identity is required")
        if (not parent_run.id or not parent_run.invocation_id
                or not child_run.id or not child_run.invocation_id):
            raise ExecutionWaitError(
                "parent and child execution identities are required")
        if (parent_run.tenant_id != child_run.tenant_id
                or child_invocation.tenant_id != parent_run.tenant_id):
            raise ExecutionWaitError("wait crosses tenant boundary")
        if (child_run.parent_run_id != parent_run.id
                or child_run.parent_node_id != node_id):
            raise ExecutionWaitError(
                "child workflow does not identify parent node")
        if (child_invocation.id != child_run.invocation_id
                or child_invocation.execution_kind != "workflow_run"
                or child_invocation.execution_id != child_run.id
                or child_invocation.parent_invocation_id
                != parent_run.invocation_id):
            raise ExecutionWaitError(
                "child invocation does not identify parent call")
        existing = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.tenant_id == parent_run.tenant_id,
            ExecutionWait.parent_execution_kind == "workflow_run",
            ExecutionWait.parent_execution_id == parent_run.id,
            ExecutionWait.parent_node_id == node_id,
        ))
        if existing:
            if (existing.invocation_id != child_invocation.id
                    or existing.child_execution_kind != "workflow_run"
                    or existing.child_execution_id != child_run.id):
                raise ExecutionWaitError(
                    "parent node already waits for another execution")
            return existing
        row = ExecutionWait(
            tenant_id=parent_run.tenant_id,
            invocation_id=child_invocation.id,
            parent_execution_kind="workflow_run",
            parent_execution_id=parent_run.id,
            parent_node_id=node_id,
            child_execution_kind="workflow_run",
            child_execution_id=child_run.id,
            deadline_at=deadline_at,
        )
        db.add(row)
        await db.flush()
        return row

    @classmethod
    async def create_run_wait(
            cls, db, *, parent_run: Run, parent_tool_call_id: str,
            child_run: Run, child_invocation: ExecutionInvocation,
            deadline_at: datetime | None,
            resume_generation: int) -> ExecutionWait:
        tool_call_id = str(parent_tool_call_id or "").strip()
        if not tool_call_id:
            raise ExecutionWaitError("parent tool call identity is required")
        generation = cls._positive_generation(resume_generation)
        parent_id = str(parent_run.id or "").strip()
        child_id = str(child_run.id or "").strip()
        tenant_id = str(parent_run.tenant_id or "").strip()
        child_invocation_id = str(child_invocation.id or "").strip()
        if (not parent_id or not child_id or not tenant_id
                or not child_invocation_id):
            raise ExecutionWaitError(
                "parent and child run identities are required")
        if parent_id == child_id:
            raise ExecutionWaitError("run cannot wait for itself")

        durable_parent = await db.scalar(select(Run).where(
            Run.id == parent_id,
            Run.tenant_id == tenant_id,
        ))
        durable_child = await db.scalar(select(Run).where(
            Run.id == child_id,
            Run.tenant_id == tenant_id,
        ))
        if durable_parent is None or durable_child is None:
            raise ExecutionWaitError("parent or child run is missing")
        if (not durable_parent.invocation_id
                or not durable_child.invocation_id
                or durable_child.invocation_id != child_invocation_id):
            raise ExecutionWaitError(
                "parent and child run identities are required")

        parent_invocation = await db.scalar(select(ExecutionInvocation).where(
            ExecutionInvocation.id == durable_parent.invocation_id,
            ExecutionInvocation.tenant_id == tenant_id,
        ))
        durable_child_invocation = await db.scalar(
            select(ExecutionInvocation).where(
                ExecutionInvocation.id == durable_child.invocation_id,
                ExecutionInvocation.tenant_id == tenant_id,
            ))
        if parent_invocation is None or durable_child_invocation is None:
            raise ExecutionWaitError("parent or child invocation is missing")

        parent_run = durable_parent
        child_run = durable_child
        child_invocation = durable_child_invocation
        child_mode = str(getattr(
            child_run.execution_mode, "value", child_run.execution_mode))
        if child_mode != "delegation":
            raise ExecutionWaitError("child run is not a delegation")
        if (child_run.session_id != parent_run.session_id
                or child_run.user_id != parent_run.user_id):
            raise ExecutionWaitError(
                "child run does not preserve parent interaction identity")
        if (parent_invocation.tenant_id != parent_run.tenant_id
                or parent_invocation.execution_kind != "run"
                or parent_invocation.execution_id != parent_run.id
                or parent_invocation.target_kind != "agent"):
            raise ExecutionWaitError(
                "parent invocation does not identify parent run")
        if (child_invocation.id != child_run.invocation_id
                or child_invocation.execution_kind != "run"
                or child_invocation.execution_id != child_run.id
                or child_invocation.target_kind != "agent"
                or child_invocation.parent_invocation_id
                != parent_invocation.id
                or child_invocation.root_invocation_id
                != parent_invocation.root_invocation_id
                or child_invocation.application_id
                != parent_invocation.application_id
                or child_invocation.callsite_id
                != f"agent-tool:{tool_call_id}"):
            raise ExecutionWaitError(
                "child invocation does not identify parent agent call")
        if (child_run.application_id != parent_run.application_id
                or child_run.application_id
                != child_invocation.application_id):
            raise ExecutionWaitError("run application identity does not match")
        existing = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.tenant_id == parent_run.tenant_id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.parent_execution_id == parent_run.id,
            ExecutionWait.parent_node_id == tool_call_id,
        ))
        if existing:
            if (existing.invocation_id != child_invocation.id
                    or existing.child_execution_kind != "run"
                    or existing.child_execution_id != child_run.id
                    or existing.resume_generation != generation):
                raise ExecutionWaitError(
                    "parent tool call already waits for another execution")
            return existing
        row = ExecutionWait(
            tenant_id=parent_run.tenant_id,
            invocation_id=child_invocation.id,
            parent_execution_kind="run",
            parent_execution_id=parent_run.id,
            parent_node_id=tool_call_id,
            child_execution_kind="run",
            child_execution_id=child_run.id,
            resume_generation=generation,
            deadline_at=deadline_at,
        )
        db.add(row)
        await db.flush()
        return row

    @classmethod
    async def settle_workflow_child(
            cls, db, *, child_run: WorkflowRun) -> int:
        if child_run.status not in cls.TERMINAL_CHILD_STATUSES:
            return 0
        parent_ids = list((await db.scalars(
            select(ExecutionWait.parent_execution_id).where(
                ExecutionWait.tenant_id == child_run.tenant_id,
                ExecutionWait.child_execution_kind == "workflow_run",
                ExecutionWait.child_execution_id == child_run.id,
                ExecutionWait.status == "pending",
            ).distinct().order_by(ExecutionWait.parent_execution_id)
        )).all())
        if not parent_ids:
            return 0
        parent_query = (select(WorkflowRun).where(
            WorkflowRun.tenant_id == child_run.tenant_id,
            WorkflowRun.id.in_(parent_ids),
        ).order_by(WorkflowRun.id))
        parents = {
            parent.id: parent for parent in (await db.scalars(
                cls._lock_if_postgresql(db, parent_query))).all()
        }
        wait_query = select(ExecutionWait).where(
            ExecutionWait.tenant_id == child_run.tenant_id,
            ExecutionWait.child_execution_kind == "workflow_run",
            ExecutionWait.child_execution_id == child_run.id,
            ExecutionWait.status == "pending",
        ).order_by(ExecutionWait.parent_execution_id, ExecutionWait.id)
        waits = list((await db.scalars(
            cls._lock_if_postgresql(db, wait_query))).all())
        if not waits:
            return 0
        if child_run.status == "completed":
            rows = list((await db.scalars(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == child_run.id,
                WorkflowNodeRun.status == "completed",
            ).order_by(WorkflowNodeRun.node_id))).all())
            result = {
                "run_id": child_run.id,
                "status": "completed",
                "outputs": {row.node_id: row.output for row in rows},
                "count": len(rows),
            }
            error = ""
        else:
            result = {
                "run_id": child_run.id,
                "status": child_run.status,
                "outputs": {},
                "count": 0,
            }
            error = str(child_run.error or "")[:2000]
        settled = 0
        now = datetime.utcnow()
        for wait in waits:
            wait.status = "ready"
            wait.result_status = child_run.status
            wait.result = result
            wait.error = error
            wait.settled_at = now
            parent = parents.get(wait.parent_execution_id)
            if (parent and parent.tenant_id == wait.tenant_id
                    and parent.status == "waiting_children"):
                wait.resume_generation = int(parent.dispatch_generation or 0)
                await cls._enqueue_parent_resume(db, parent)
            settled += 1
        await db.flush()
        return settled

    @classmethod
    async def settle_run_child(cls, db, *, child_run: Run) -> int:
        status, result, error = cls._run_result(child_run)
        candidates = list((await db.scalars(select(ExecutionWait).where(
            ExecutionWait.tenant_id == child_run.tenant_id,
            ExecutionWait.child_execution_kind == "run",
            ExecutionWait.child_execution_id == child_run.id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.status.in_(cls.ACTIVE_WAIT_STATUSES),
        ).order_by(ExecutionWait.parent_execution_id,
                   ExecutionWait.id))).all())
        parent_ids = sorted({
            wait.parent_execution_id for wait in candidates
        })
        if not parent_ids:
            return 0
        parent_query = (select(Run).where(
            Run.tenant_id == child_run.tenant_id,
            Run.id.in_(parent_ids),
        ).order_by(Run.id))
        parents = {
            parent.id: parent for parent in (await db.scalars(
                cls._lock_if_postgresql(db, parent_query))).all()
        }
        wait_query = (select(ExecutionWait).where(
            ExecutionWait.tenant_id == child_run.tenant_id,
            ExecutionWait.child_execution_kind == "run",
            ExecutionWait.child_execution_id == child_run.id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.status.in_(cls.ACTIVE_WAIT_STATUSES),
        ).order_by(ExecutionWait.parent_execution_id, ExecutionWait.id))
        waits = list((await db.scalars(
            cls._lock_if_postgresql(db, wait_query))).all())
        settled = 0
        now = datetime.utcnow()
        for wait in waits:
            if wait.status == "ready":
                if wait.result_status == "timed_out":
                    continue
                if (wait.result_status == status
                        and wait.result == result
                        and wait.error == error):
                    continue
                raise ExecutionWaitError(
                    "conflicting run child settlement")
            wait.status = "ready"
            wait.result_status = status
            wait.result = deepcopy(result)
            wait.error = error
            wait.settled_at = now
            parent = parents.get(wait.parent_execution_id)
            if cls._run_parent_matches_wait(parent, wait):
                await cls._enqueue_run_parent_resume(db, parent)
            settled += 1
        if settled:
            await db.flush()
        return settled

    @classmethod
    async def timeout_run_wait(
            cls, db, *, tenant_id: str, wait_id: str,
            now: datetime) -> str | None:
        candidate = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.id == wait_id,
            ExecutionWait.tenant_id == tenant_id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.child_execution_kind == "run",
            ExecutionWait.status.in_(cls.ACTIVE_WAIT_STATUSES),
        ))
        if candidate is None:
            return None
        parent, active = await cls._lock_run_parent_and_active_waits(
            db,
            tenant_id=tenant_id,
            parent_execution_id=candidate.parent_execution_id,
        )
        wait = next((item for item in active if item.id == wait_id), None)
        if wait is None or wait.status != "pending":
            return None
        if wait.deadline_at is None or wait.deadline_at > now:
            return None
        wait.status = "ready"
        wait.result_status = "timed_out"
        wait.result = {
            "schema_version": 1,
            "status": "timed_out",
            "content": "",
            "error": {
                "code": "agent_delegation_timeout",
                "message": "delegated agent timed out",
            },
        }
        wait.error = "delegated agent timed out"
        wait.settled_at = now
        if cls._run_parent_matches_wait(parent, wait):
            await cls._enqueue_run_parent_resume(db, parent)
        await db.flush()
        return wait.child_execution_id

    @classmethod
    def _run_parent_matches_wait(
            cls, parent: Run | None, wait: ExecutionWait) -> bool:
        return bool(
            parent
            and parent.tenant_id == wait.tenant_id
            and cls._run_status(parent) == "waiting_children"
            and wait.resume_generation > 0
            and int(parent.dispatch_generation or 0)
            == wait.resume_generation
        )

    @staticmethod
    async def _enqueue_run_parent_resume(db, parent_run: Run) -> None:
        if not parent_run.invocation_id:
            raise ExecutionWaitError("parent run has no Invocation identity")
        invocation = await db.get(
            ExecutionInvocation, parent_run.invocation_id)
        session = await db.scalar(select(Session).where(
            Session.id == parent_run.session_id,
            Session.tenant_id == parent_run.tenant_id,
        ))
        if invocation is None or session is None:
            raise ExecutionWaitError("parent run dispatch identity is missing")
        await ExecutionDispatchOutboxService.enqueue_run(
            db,
            run=parent_run,
            invocation=invocation,
            tenant_id=parent_run.tenant_id,
            application_id=parent_run.application_id,
            workspace_id=session.workspace_id,
            resume=True,
            manual_resume=False,
            dispatch_generation=int(parent_run.dispatch_generation or 0),
        )

    @classmethod
    async def suspend_workflow_parent(
            cls, db, *, parent_run: WorkflowRun,
            wait_ids: list[str]) -> int:
        wanted = {str(wait_id) for wait_id in wait_ids if wait_id}
        if not wanted:
            raise ExecutionWaitError("at least one wait is required")
        locked_parent, active = await cls._lock_parent_and_active_waits(
            db, tenant_id=parent_run.tenant_id,
            parent_execution_id=parent_run.id)
        active_by_id = {wait.id: wait for wait in active}
        if not locked_parent or not wanted.issubset(active_by_id):
            raise ExecutionWaitError("wait record is missing")
        requested = [active_by_id[wait_id] for wait_id in wanted]
        if any(
            wait.tenant_id != parent_run.tenant_id
            or wait.parent_execution_kind != "workflow_run"
            or wait.parent_execution_id != parent_run.id
            or wait.status not in cls.ACTIVE_WAIT_STATUSES
            for wait in requested
        ):
            raise ExecutionWaitError("wait does not belong to parent workflow")
        locked_parent.dispatch_generation = int(
            locked_parent.dispatch_generation or 0) + 1
        locked_parent.status = "waiting_children"
        generation = locked_parent.dispatch_generation
        for wait in active:
            wait.resume_generation = generation
        if any(wait.status == "ready" for wait in active):
            await cls._enqueue_parent_resume(db, locked_parent)
        await db.flush()
        return generation

    @staticmethod
    async def _enqueue_parent_resume(db, parent_run: WorkflowRun) -> None:
        if not parent_run.invocation_id:
            raise ExecutionWaitError(
                "parent workflow has no Invocation identity")
        invocation = await db.get(
            ExecutionInvocation, parent_run.invocation_id)
        if not invocation:
            raise ExecutionWaitError(
                "parent workflow Invocation is missing")
        await ExecutionDispatchOutboxService.enqueue_workflow(
            db, run=parent_run, invocation=invocation, resume=True,
            dispatch_generation=int(parent_run.dispatch_generation or 0))


class ExecutionWaitRecovery:
    """Bounded database-fact recovery for terminal, expired, or missed waits."""

    @classmethod
    async def recover_due(cls, *, limit: int = 100) -> int:
        if limit < 1:
            return 0
        now = datetime.utcnow()
        async with db_mod.session_factory() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            query = (select(ExecutionWait).where(
                ExecutionWait.parent_execution_kind == "workflow_run",
                ExecutionWait.child_execution_kind == "workflow_run",
                ExecutionWait.status.in_(("pending", "ready")))
                .order_by(ExecutionWait.parent_execution_id,
                          ExecutionWait.id).limit(limit))
            waits = list((await db.scalars(query)).all())
            recovered = 0
            for candidate in waits:
                parent, active = await \
                    ExecutionWaitService._lock_parent_and_active_waits(
                        db, tenant_id=candidate.tenant_id,
                        parent_execution_id=candidate.parent_execution_id)
                wait = next(
                    (item for item in active if item.id == candidate.id),
                    None)
                if not wait:
                    continue
                counted = False
                if wait.status == "pending":
                    child = await db.get(
                        WorkflowRun, wait.child_execution_id)
                    if (child and child.tenant_id == wait.tenant_id
                            and child.status in
                            ExecutionWaitService.TERMINAL_CHILD_STATUSES):
                        settled = await \
                            ExecutionWaitService.settle_workflow_child(
                                db, child_run=child)
                        recovered += settled
                        counted = settled > 0
                    elif wait.deadline_at and wait.deadline_at <= now:
                        wait.status = "ready"
                        wait.result_status = "timed_out"
                        wait.result = {
                            "run_id": wait.child_execution_id,
                            "status": "timed_out",
                            "outputs": {},
                            "count": 0,
                        }
                        wait.error = "child wait deadline exceeded"
                        wait.settled_at = now
                        recovered += 1
                        counted = True
                if wait.status != "ready":
                    if (not parent or parent.tenant_id != wait.tenant_id
                            or parent.status != "running"):
                        continue
                    try:
                        locked = await redis_client.exists(
                            f"lock:run:{parent.id}")
                    except Exception:
                        continue
                    if locked:
                        continue
                    await ExecutionWaitService.suspend_workflow_parent(
                        db, parent_run=parent, wait_ids=[wait.id])
                    if not counted:
                        recovered += 1
                        counted = True
                    continue
                if (parent and parent.tenant_id == wait.tenant_id
                        and parent.status == "running"):
                    try:
                        locked = await redis_client.exists(
                            f"lock:run:{parent.id}")
                    except Exception:
                        locked = True
                    if not locked:
                        await ExecutionWaitService.suspend_workflow_parent(
                            db, parent_run=parent, wait_ids=[wait.id])
                        if not counted:
                            recovered += 1
                            counted = True
                if (not parent or parent.tenant_id != wait.tenant_id
                        or parent.status != "waiting_children"
                        or int(parent.dispatch_generation or 0) < 1):
                    continue
                wait.resume_generation = int(parent.dispatch_generation)
                await ExecutionWaitService._enqueue_parent_resume(db, parent)
                if not counted:
                    recovered += 1
            await db.commit()
            return recovered
