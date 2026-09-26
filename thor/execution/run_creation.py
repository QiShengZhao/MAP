"""Atomic creation of an interactive root Agent run."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

from thor.control_plane.registry import (
    ControlPlaneRegistry,
    RegistryError,
)
from thor.domain.models import Message, Run, RunExecutionMode, Session
from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService
from thor.execution.invocations import InvocationService
from thor_platform import db as db_mod
from thor_platform.config import settings
from thor_platform.db_bindings import AGENT_CONTROL


class RunCreationError(ValueError):
    """Raised when root execution identity is incomplete or contradictory."""


@dataclass(frozen=True)
class RootRunCreationResult:
    """Detached, immutable facts needed after the database commit."""

    tenant_id: str
    user_id: str
    workspace_id: str
    application_id: str
    session_id: str
    run_id: str
    message_id: str
    invocation_id: str
    execution_mode: str
    target_id: str
    target_version: str
    definition_digest: str


def _required_text(name: str, value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise RunCreationError(f"{name} is required")
    return value


def _agent_invocation_facts(agent, agent_config: dict) -> tuple[str, str, str]:
    """Copy the selected Agent definition before hashing immutable facts."""
    if agent is None:
        raise RunCreationError("agent is required")
    config = copy.deepcopy(agent_config or {})
    definition = {
        "definition_id": _required_text("agent definition id", agent.definition_id),
        "name": str(agent.name or ""),
        "instructions": str(agent.instructions or ""),
        "model": str(agent.model or ""),
        "tool_names": copy.deepcopy(agent.tool_names or []),
        "handoffs": copy.deepcopy(agent.handoffs or []),
        "run_agent_config": config,
    }
    digest = hashlib.sha256(
        json.dumps(
            definition, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    version = (
        "builtin:legacy"
        if definition["definition_id"] == "builtin:default"
        else "legacy:unversioned"
    )
    return definition["definition_id"], version, f"sha256:{digest}"


async def resolve_active_application(
    application_id: str,
    *,
    tenant_id: str,
    env: str,
):
    """Resolve one active application without disclosing other scopes."""
    application_id = _required_text("application id", application_id)
    tenant_id = _required_text("tenant id", tenant_id)
    try:
        async with db_mod.tenant_session_for(
                AGENT_CONTROL, tenant_id) as control_db:
            application = await ControlPlaneRegistry(
                control_db).get_application(
                    application_id,
                    tenant_id=tenant_id,
                    env=env,
                )
    except RegistryError as exc:
        raise RunCreationError("application not found") from exc
    if application.status != "active":
        raise RunCreationError("application not found")
    return application


async def create_root_run(
    db,
    *,
    tenant_id: str,
    user_id: str,
    application_id: str,
    workspace_id: str,
    session: Session,
    agent,
    agent_config: dict,
    input_text: str,
) -> RootRunCreationResult:
    """Atomically create a root Run, Invocation, Message and dispatch intent.

    The caller supplies already-authorized identity facts.  This function
    validates their consistency and owns the only commit for the root
    execution.  The generation-zero outbox intent is flushed before that
    commit; callers may relay the committed intent afterward as best effort.
    """
    tenant_id = _required_text("tenant id", tenant_id)
    user_id = _required_text("user id", user_id)
    application_id = _required_text("application id", application_id)
    workspace_id = _required_text("workspace id", workspace_id)
    input_text = str(input_text or "")
    if not input_text.strip():
        raise RunCreationError("input text is required")
    if session is None:
        raise RunCreationError("session is required")
    if (
        session.tenant_id != tenant_id
        or session.user_id != user_id
        or session.workspace_id != workspace_id
        or session.application_id != application_id
    ):
        raise RunCreationError("session identity does not match root run")

    target_id, target_version, definition_digest = _agent_invocation_facts(
        agent, agent_config,
    )
    try:
        run = Run(
            tenant_id=tenant_id,
            session_id=session.id,
            user_id=user_id,
            agent_config=copy.deepcopy(agent_config or {}),
            application_id=application_id,
            execution_mode=RunExecutionMode.interactive,
        )
        db.add(run)
        await db.flush()

        message = Message(
            tenant_id=tenant_id,
            session_id=session.id,
            run_id=run.id,
            role="user",
            content={"text": input_text},
        )
        db.add(message)
        invocation = await InvocationService.create_root(
            db,
            tenant_id=tenant_id,
            execution_kind="run",
            execution_id=run.id,
            application_id=application_id,
            environment=settings.THOR_AGENT_ENV,
            task_revision=0,
            target_kind="agent",
            target_id=target_id,
            target_version=target_version,
            definition_digest=definition_digest,
            callsite_id="api:create_message",
        )
        run.invocation_id = invocation.id
        await ExecutionDispatchOutboxService.enqueue_run(
            db,
            run=run,
            invocation=invocation,
            tenant_id=tenant_id,
            application_id=application_id,
            workspace_id=workspace_id,
            resume=False,
            manual_resume=False,
            dispatch_generation=0,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return RootRunCreationResult(
        tenant_id=tenant_id,
        user_id=user_id,
        workspace_id=workspace_id,
        application_id=application_id,
        session_id=session.id,
        run_id=run.id,
        message_id=message.id,
        invocation_id=invocation.id,
        execution_mode=RunExecutionMode.interactive.value,
        target_id=target_id,
        target_version=target_version,
        definition_digest=definition_digest,
    )
