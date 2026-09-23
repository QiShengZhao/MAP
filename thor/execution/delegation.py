"""Atomic creation of durable Agent-to-Agent delegation executions."""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, text

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (
    ExecutionDispatchOutbox,
    ExecutionInvocation,
    Run,
    RunExecutionMode,
    RunState,
    RunStatus,
    Session,
)
from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService
from thor.execution.invocations import (
    InvocationIdentityError,
    InvocationService,
    invocation_depth,
)
from thor.execution.run_creation import _agent_invocation_facts
from thor.execution.waits import ExecutionWaitError, ExecutionWaitService
from thor.runtime.agents import AGENT_TOOL_PREFIX, AgentRegistry
from thor.runtime.state import StateService, normalize_pending_tool_batch
from thor_platform.config import settings


class AgentDelegationError(ValueError):
    """Raised before contradictory delegation facts are committed."""


@dataclass(frozen=True)
class AgentDelegationResult:
    parent_run_id: str
    child_run_id: str
    child_invocation_id: str
    wait_id: str
    outbox_id: str
    resume_generation: int
    checkpoint_version: int


def _required_text(name: str, value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise AgentDelegationError(f"{name} is required")
    return value


def _status_value(value) -> str:
    return str(getattr(value, "value", value))


def _build_pending_batch(
        *, target_name: str, question: str, tool_call_id: str,
        turn: int, assistant_message: dict, ordered_calls: list,
        cursor: int, prior_results: dict, prior_evidence: list) -> dict:
    if (isinstance(turn, bool) or not isinstance(turn, int) or turn < 0):
        raise AgentDelegationError("turn must be a non-negative integer")
    if (isinstance(cursor, bool) or not isinstance(cursor, int)
            or cursor < 0 or cursor >= len(ordered_calls)):
        raise AgentDelegationError("cursor must identify the delegated call")
    if not isinstance(prior_results, dict):
        raise AgentDelegationError("prior results must be an object")
    if not isinstance(prior_evidence, list):
        raise AgentDelegationError("prior evidence must be an array")
    if (not isinstance(assistant_message, dict)
            or assistant_message.get("role") != "assistant"):
        raise AgentDelegationError(
            "assistant message must identify the delegated batch")
    assistant_calls = assistant_message.get("tool_calls")
    if not isinstance(assistant_calls, list):
        raise AgentDelegationError(
            "assistant message must contain tool calls")
    assistant_facts = []
    for item in assistant_calls:
        if not isinstance(item, dict):
            raise AgentDelegationError(
                "assistant tool calls must contain objects")
        function = item.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            args = function.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (TypeError, ValueError) as exc:
                    raise AgentDelegationError(
                        "assistant tool call arguments are invalid") from exc
        else:
            name = item.get("name")
            args = item.get("args")
        assistant_facts.append({
            "id": item.get("id"),
            "name": name,
            "args": args,
        })
    ordered_facts = [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "args": item.get("args"),
        } if isinstance(item, dict) else None
        for item in ordered_calls
    ]
    if assistant_facts != ordered_facts:
        raise AgentDelegationError(
            "assistant tool calls do not match ordered calls")

    calls = []
    for index, raw in enumerate(ordered_calls):
        if not isinstance(raw, dict):
            raise AgentDelegationError("ordered calls must contain objects")
        call_id = _required_text("tool call id", raw.get("id"))
        name = _required_text("tool name", raw.get("name"))
        args = raw.get("args")
        if not isinstance(args, dict):
            raise AgentDelegationError("tool call args must be an object")
        if index < cursor:
            result = prior_results.get(call_id)
            if not isinstance(result, dict):
                raise AgentDelegationError(
                    "calls before the delegation require durable results")
            state = "completed"
        elif index == cursor:
            if call_id != tool_call_id or name != f"{AGENT_TOOL_PREFIX}{target_name}":
                raise AgentDelegationError(
                    "cursor does not identify the requested delegation")
            if str(args.get("question") or "").strip() != question:
                raise AgentDelegationError(
                    "delegation question does not match tool arguments")
            state = "waiting"
            result = None
        else:
            state = "pending"
            result = None
        calls.append({
            "id": call_id,
            "name": name,
            "args": copy.deepcopy(args),
            "state": state,
            "result": copy.deepcopy(result),
        })

    try:
        batch = normalize_pending_tool_batch({
            "schema_version": 1,
            "turn": turn,
            "assistant_message": copy.deepcopy(assistant_message),
            "calls": calls,
            "cursor": cursor,
            "evidence": copy.deepcopy(prior_evidence),
        })
    except (TypeError, ValueError) as exc:
        raise AgentDelegationError(str(exc)) from exc
    if batch is None:
        raise AgentDelegationError("pending delegation batch is required")
    return batch


class AgentDelegationService:
    """Own the single commit that makes one child delegation durable.

    This is a Runner-internal boundary. ``caller_agent_name`` must be the
    Agent that produced ``assistant_message``; the full assistant tool-call
    batch is compared with ``ordered_calls`` before any database write.
    """

    @classmethod
    async def cancel_waiting_parent(
            cls, db, *, tenant_id: str,
            parent_run_id: str) -> list[str]:
        """Persist one waiting parent's cancellation before Redis signalling.

        The caller owns commit and must not signal returned child IDs until
        that commit succeeds. Non-waiting Runs retain the historical
        Redis-cooperative cancellation behavior and therefore return no child
        IDs without changing their durable state.
        """
        tenant_id = _required_text("tenant id", tenant_id)
        parent_run_id = _required_text("parent run id", parent_run_id)
        parent, waits = (
            await ExecutionWaitService._lock_run_parent_and_active_waits(
                db, tenant_id=tenant_id,
                parent_execution_id=parent_run_id))
        if parent is None:
            raise AgentDelegationError("parent run is missing")
        status = _status_value(parent.status)
        if status == RunStatus.cancelled.value:
            cancelled_query = (select(ExecutionWait).where(
                ExecutionWait.tenant_id == tenant_id,
                ExecutionWait.parent_execution_kind == "run",
                ExecutionWait.parent_execution_id == parent.id,
                ExecutionWait.status == "cancelled",
                ExecutionWait.result_status == "cancelled",
            ).order_by(ExecutionWait.id))
            waits = list((await db.scalars(
                ExecutionWaitService._lock_if_postgresql(
                    db, cancelled_query))).all())
        elif status != RunStatus.waiting_children.value:
            return []
        if not waits:
            if status == RunStatus.cancelled.value:
                return []
            raise AgentDelegationError(
                "waiting parent has no active delegation")

        child_ids = []
        for wait in waits:
            try:
                child = await ExecutionWaitService.resolve_run_wait_child(
                    db, parent=parent, wait=wait)
            except ExecutionWaitError as exc:
                raise AgentDelegationError(
                    "delegation child identity does not match parent") from exc
            if wait.resume_generation != int(
                    parent.dispatch_generation or 0):
                raise AgentDelegationError(
                    "delegation child identity does not match parent")
            child_ids.append(child.id)

        if status == RunStatus.cancelled.value:
            return sorted(set(child_ids))

        cancelled_at = datetime.utcnow()
        parent.status = RunStatus.cancelled
        parent.status_reason = "user_cancelled"
        parent.finished_at = cancelled_at
        for wait in waits:
            wait.status = "cancelled"
            wait.result_status = "cancelled"
            wait.result = {
                "schema_version": 1,
                "status": "cancelled",
                "content": "",
                "error": {
                    "code": "parent_cancelled",
                    "message": "parent run cancelled",
                },
            }
            wait.error = "parent run cancelled"
            wait.settled_at = cancelled_at
        await db.flush()
        return sorted(set(child_ids))

    @staticmethod
    def _lock_parent_query(query, db):
        if db.get_bind().dialect.name == "postgresql":
            return query.with_for_update()
        return query

    @classmethod
    async def _existing_result(
            cls, db, *, tenant_id: str, parent: Run,
            parent_invocation: ExecutionInvocation, session: Session,
            caller, target, target_id: str, target_version: str,
            definition_digest: str, question: str, tool_call_id: str,
            turn: int, batch: dict) -> AgentDelegationResult | None:
        callsite = f"agent-tool:{tool_call_id}"
        invocations = list((await db.scalars(select(
            ExecutionInvocation).where(
                ExecutionInvocation.tenant_id == tenant_id,
                ExecutionInvocation.parent_invocation_id
                == parent_invocation.id,
                ExecutionInvocation.callsite_id == callsite,
            ).order_by(ExecutionInvocation.id))).all())
        if not invocations:
            return None
        if len(invocations) != 1:
            raise AgentDelegationError(
                "delegation callsite has conflicting invocations")
        invocation = invocations[0]
        child = await db.scalar(select(Run).where(
            Run.id == invocation.execution_id,
            Run.tenant_id == tenant_id,
        ))
        wait = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.tenant_id == tenant_id,
            ExecutionWait.parent_execution_kind == "run",
            ExecutionWait.parent_execution_id == parent.id,
            ExecutionWait.parent_node_id == tool_call_id,
        ))
        outbox = None if child is None else await db.scalar(
            select(ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.tenant_id == tenant_id,
                ExecutionDispatchOutbox.execution_kind == "run",
                ExecutionDispatchOutbox.execution_id == child.id,
                ExecutionDispatchOutbox.dispatch_generation == 0,
            ))
        checkpoint = await db.scalar(select(RunState).where(
            RunState.run_id == parent.id,
            RunState.tenant_id == tenant_id,
        ))
        expected_input = {
            "schema_version": 1,
            "question": question,
            "caller": {
                "run_id": parent.id,
                "tool_call_id": tool_call_id,
                "agent_name": caller.name,
                "turn": turn,
            },
            "max_turns": 8,
        }
        checkpoint_state = checkpoint.state if checkpoint is not None else {}
        if (
            child is None
            or wait is None
            or outbox is None
            or checkpoint is None
            or child.tenant_id != tenant_id
            or child.session_id != session.id
            or child.user_id != parent.user_id
            or child.application_id != parent.application_id
            or invocation.execution_kind != "run"
            or invocation.execution_id != child.id
            or invocation.target_kind != "agent"
            or invocation.target_id != target_id
            or invocation.target_version != target_version
            or invocation.definition_digest != definition_digest
            or invocation.parent_invocation_id != parent_invocation.id
            or invocation.root_invocation_id
            != parent_invocation.root_invocation_id
            or invocation.application_id != parent_invocation.application_id
            or invocation.environment != parent_invocation.environment
            or invocation.task_revision != parent_invocation.task_revision
            or invocation.callsite_id != callsite
            or child.invocation_id != invocation.id
            or child.execution_mode != RunExecutionMode.delegation
            or child.agent_config != {"agent": target.name}
            or child.input_payload != expected_input
            or wait.parent_execution_kind != "run"
            or wait.parent_execution_id != parent.id
            or wait.parent_node_id != tool_call_id
            or wait.child_execution_kind != "run"
            or wait.status not in {"pending", "ready"}
            or wait.invocation_id != invocation.id
            or wait.child_execution_id != child.id
            or wait.resume_generation != int(parent.dispatch_generation or 0)
            or outbox.invocation_id != invocation.id
            or outbox.application_id != parent.application_id
            or outbox.execution_kind != "run"
            or outbox.execution_id != child.id
            or outbox.dispatch_generation != 0
            or bool(outbox.resume)
            or checkpoint.tenant_id != tenant_id
            or not isinstance(checkpoint_state, dict)
            or checkpoint_state.get("_schema") != 4
            or checkpoint_state.get("current_agent") != caller.name
            or checkpoint_state.get("iteration") != turn
            or checkpoint_state.get("turn") != turn
            or checkpoint_state.get("pending_tool_batch") != batch
            or _status_value(parent.status) != RunStatus.waiting_children.value
            or int(parent.dispatch_generation or 0) < 1
        ):
            raise AgentDelegationError("delegation retry conflicts with durable facts")
        return AgentDelegationResult(
            parent_run_id=parent.id,
            child_run_id=child.id,
            child_invocation_id=invocation.id,
            wait_id=wait.id,
            outbox_id=outbox.id,
            resume_generation=wait.resume_generation,
            checkpoint_version=int(checkpoint.version or 0),
        )

    @classmethod
    async def start(
            cls, db, *, tenant_id: str, workspace_id: str,
            parent_run_id: str, caller_invocation_id: str,
            caller_agent_name: str, target_agent_name: str,
            question: str, tool_call_id: str, turn: int,
            assistant_message: dict, ordered_calls: list, cursor: int,
            prior_results: dict, prior_evidence: list,
            history: list, seq: int = 0,
            usage_partial: dict | None = None,
            tool_results: dict | None = None,
            commit_transaction: bool = True) -> AgentDelegationResult:
        tenant_id = _required_text("tenant id", tenant_id)
        workspace_id = _required_text("workspace id", workspace_id)
        parent_run_id = _required_text("parent run id", parent_run_id)
        caller_invocation_id = _required_text(
            "caller invocation id", caller_invocation_id)
        caller_agent_name = _required_text(
            "caller agent name", caller_agent_name)
        target_agent_name = _required_text(
            "target agent name", target_agent_name)
        question = _required_text("delegation question", question)
        tool_call_id = _required_text("tool call id", tool_call_id)
        batch = _build_pending_batch(
            target_name=target_agent_name,
            question=question,
            tool_call_id=tool_call_id,
            turn=turn,
            assistant_message=assistant_message,
            ordered_calls=ordered_calls,
            cursor=cursor,
            prior_results=prior_results,
            prior_evidence=prior_evidence,
        )

        try:
            if (db.get_bind().dialect.name == "sqlite"
                    and not db.in_transaction()):
                await db.execute(text("BEGIN IMMEDIATE"))
            parent_query = select(Run).where(
                Run.id == parent_run_id,
                Run.tenant_id == tenant_id,
            )
            parent = await db.scalar(cls._lock_parent_query(parent_query, db))
            if parent is None or not parent.invocation_id:
                raise AgentDelegationError(
                    "parent run or root invocation is missing")
            if parent.invocation_id != caller_invocation_id:
                raise AgentDelegationError(
                    "caller invocation does not identify parent run")
            session_query = select(Session).where(
                Session.id == parent.session_id,
                Session.tenant_id == tenant_id,
            )
            session = await db.scalar(
                cls._lock_parent_query(session_query, db))
            invocation_query = select(ExecutionInvocation).where(
                ExecutionInvocation.id == caller_invocation_id,
                ExecutionInvocation.tenant_id == tenant_id,
            )
            parent_invocation = await db.scalar(
                cls._lock_parent_query(invocation_query, db))
            if (
                session is None
                or parent_invocation is None
                or session.workspace_id != workspace_id
                or session.user_id != parent.user_id
                or session.application_id != parent.application_id
                or parent_invocation.execution_kind != "run"
                or parent_invocation.execution_id != parent.id
                or parent_invocation.application_id != parent.application_id
                or parent_invocation.target_kind != "agent"
            ):
                raise AgentDelegationError(
                    "parent delegation identity does not match")

            registry = await AgentRegistry.load(
                db, tenant_id, application_id=parent.application_id)
            caller = registry.get_exact(caller_agent_name)
            target = registry.get_exact(target_agent_name)
            if (
                caller is None
                or target is None
                or target.name == caller.name
                or target.name not in registry.agent_tools
            ):
                raise AgentDelegationError(
                    "target agent is not exposed to the caller")

            child_config = {"agent": target.name}
            target_id, target_version, definition_digest = \
                _agent_invocation_facts(target, child_config)

            try:
                depth = await invocation_depth(
                    db,
                    tenant_id=tenant_id,
                    invocation_id=parent_invocation.id,
                    max_nodes=max(
                        int(settings.AGENT_DELEGATION_MAX_DEPTH) + 2, 2),
                )
            except InvocationIdentityError as exc:
                raise AgentDelegationError(
                    "parent invocation lineage is invalid") from exc
            if depth >= int(settings.AGENT_DELEGATION_MAX_DEPTH):
                raise AgentDelegationError(
                    "agent delegation depth limit reached")

            existing = await cls._existing_result(
                db,
                tenant_id=tenant_id,
                parent=parent,
                parent_invocation=parent_invocation,
                session=session,
                caller=caller,
                target=target,
                target_id=target_id,
                target_version=target_version,
                definition_digest=definition_digest,
                question=question,
                tool_call_id=tool_call_id,
                turn=turn,
                batch=batch,
            )
            if existing is not None:
                if commit_transaction:
                    await db.commit()
                return existing

            if _status_value(parent.status) != RunStatus.running.value:
                raise AgentDelegationError(
                    "parent run is not running")

            child = Run(
                tenant_id=tenant_id,
                session_id=session.id,
                user_id=parent.user_id,
                application_id=parent.application_id,
                status=RunStatus.queued,
                dispatch_generation=0,
                execution_mode=RunExecutionMode.delegation,
                input_payload={
                    "schema_version": 1,
                    "question": question,
                    "caller": {
                        "run_id": parent.id,
                        "tool_call_id": tool_call_id,
                        "agent_name": caller.name,
                        "turn": turn,
                    },
                    "max_turns": 8,
                },
                output_payload={},
                agent_config=child_config,
            )
            db.add(child)
            await db.flush()
            child_invocation = await InvocationService.create_child(
                db,
                parent_invocation_id=parent_invocation.id,
                tenant_id=tenant_id,
                parent_execution_kind="run",
                parent_execution_id=parent.id,
                execution_kind="run",
                execution_id=child.id,
                target_kind="agent",
                target_id=target_id,
                target_version=target_version,
                definition_digest=definition_digest,
                callsite_id=f"agent-tool:{tool_call_id}",
            )
            child.invocation_id = child_invocation.id
            await db.flush()

            generation = int(parent.dispatch_generation or 0) + 1
            parent.dispatch_generation = generation
            wait = await ExecutionWaitService.create_run_wait(
                db,
                parent_run=parent,
                parent_tool_call_id=tool_call_id,
                child_run=child,
                child_invocation=child_invocation,
                deadline_at=datetime.utcnow() + timedelta(
                    seconds=int(settings.AGENT_DELEGATION_TIMEOUT_SECONDS)),
                resume_generation=generation,
            )
            outbox = await ExecutionDispatchOutboxService.enqueue_run(
                db,
                run=child,
                invocation=child_invocation,
                tenant_id=tenant_id,
                application_id=parent.application_id,
                workspace_id=workspace_id,
                resume=False,
                manual_resume=False,
                dispatch_generation=0,
            )
            checkpoint = await StateService.checkpoint(
                db,
                tenant_id,
                parent.id,
                current_agent=caller.name,
                turn=turn,
                history=copy.deepcopy(history),
                pending_tool_batch=batch,
                seq=seq,
                usage_partial=copy.deepcopy(usage_partial or {}),
                tool_results=copy.deepcopy(tool_results or {}),
                commit=False,
            )
            parent.status = RunStatus.waiting_children
            await db.flush()
            if commit_transaction:
                await db.commit()
        except asyncio.CancelledError:
            try:
                await asyncio.shield(db.rollback())
            finally:
                raise
        except Exception:
            await db.rollback()
            raise

        return AgentDelegationResult(
            parent_run_id=parent.id,
            child_run_id=child.id,
            child_invocation_id=child_invocation.id,
            wait_id=wait.id,
            outbox_id=outbox.id,
            resume_generation=generation,
            checkpoint_version=int(checkpoint.version or 0),
        )
